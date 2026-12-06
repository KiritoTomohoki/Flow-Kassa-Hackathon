import fcntl
import json
import os
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo


def uid():
    return uuid4().hex


def stamp(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now():
    return datetime.now(UTC)


def dt(s):
    return datetime.fromisoformat(s)


def rub(k):
    return f"{k // 100:,}".replace(",", " ") + " ₽"


def hm(d, s):
    return dt(s).astimezone(ZoneInfo(d.get("timezone", "Europe/Moscow"))).strftime("%H:%M")


def day(d, x):
    local = dt(x["start"]).astimezone(ZoneInfo(d.get("timezone", "Europe/Moscow")))
    return f"{local.day:02}.{local.month:02}"


def span(d, x):
    return hm(d, x["start"]) + "–" + hm(d, x["end"])


def short(pid):
    """Provider IDs share time-based prefixes: keep the head and the tail."""
    pid = str(pid or "")
    return pid if len(pid) <= 16 else pid[:11] + "…" + pid[-4:]


def event(d, kind, text, customer=None):
    """Decision journal for the screen: input, decision, call and outcome. No secrets."""
    log = d.setdefault("events", [])
    log.append(dict(at=stamp(now()), kind=kind, customer_id=customer, text=text))
    del log[:-200]


def seed(b, shop, rate, pct, zone, mode):
    local = now().astimezone(ZoneInfo(zone))
    day = local.replace(hour=14, minute=0, second=0, microsecond=0)
    if day <= local:
        day += timedelta(days=1)

    def at(h):
        return stamp(day.replace(hour=h))

    def booking(i, c, a, z, paid, pid):
        return dict(
            branch_id=b,
            id=i,
            customer_id=c,
            start=at(a),
            end=at(z),
            status="confirmed",
            total=(z - a) * rate,
            received=paid,
            payment_id=pid,
            source_id=None,
        )

    return dict(
        branch_id=b,
        shop_id=shop,
        hourly=rate,
        deposit_percent=pct,
        timezone=zone,
        gateway=mode,
        bookings=[
            booking("current", "alex", 14, 16, 0, None),
            booking(
                "old",
                "original",
                16,
                19,
                3 * rate * pct // 100 if mode == "fixture" else 0,
                "old-payment" if mode == "fixture" else None,
            ),
        ],
        messages=[],
        offers=[],
        checkouts=[],
        refunds=[],
        queue={},
        keys={},
        dirty=False,
        sim={},
        tokens={
            c: secrets.token_urlsafe(32) for c in ["admin", "alex", "anna", "next"]
        },
    )


class Store:
    """One writer process. One atomic SQLite snapshot per independent studio."""

    def __init__(self, path, mode):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.guard = open(str(p) + ".lock", "a")
        fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db = sqlite3.connect(p, check_same_thread=False)
        p.chmod(0o600)
        v = self.db.execute("pragma user_version").fetchone()[0]
        if v > 1:
            raise RuntimeError("Unsupported database version")
        with self.db:
            if not v:
                self.db.execute(
                    "create table studios(branch_id text primary key, data text not null check(json_valid(data)))"
                )
                self.db.execute("pragma user_version=1")
            self.mode = mode
            for branch, config in self.configs().items():
                if self.db.execute(
                    "select 1 from studios where branch_id=?", (branch,)
                ).fetchone():
                    continue
                d = seed(
                    branch, mode=mode if branch == "studio" else "fixture", **config
                )
                # Only the operator can bind a known historical test payment at first seed.
                if d["gateway"] == "mcp" and os.getenv("FLOW_OLD_TEST_PAYMENT_ID"):
                    if d["shop_id"] != "1548828":
                        raise ValueError("Wrong test shop")
                    d["bookings"][1].update(
                        payment_id=os.environ["FLOW_OLD_TEST_PAYMENT_ID"],
                        received=3 * d["hourly"] * d["deposit_percent"] // 100,
                    )
                self.db.execute(
                    "insert or ignore into studios values (?,?)",
                    (d["branch_id"], json.dumps(d)),
                )
        if self.read("studio")["gateway"] != mode:
            raise RuntimeError("Use a separate FLOW_DB per payment mode")

    @staticmethod
    def configs():
        path = Path(__file__).resolve().parents[1] / "contracts/studios.json"
        return json.loads(path.read_text())

    def create_session(self, sid):
        """Public demo: an isolated copy of both studios with its own role links."""
        keys = []
        with self.db:
            for branch, config in self.configs().items():
                d = seed(
                    branch, mode=self.mode if branch == "studio" else "fixture", **config
                )
                d.update(key=f"{sid}.{branch}", created=stamp(now()))
                self.db.execute(
                    "insert into studios values (?,?)", (d["key"], json.dumps(d))
                )
                keys.append(d["key"])
        return keys

    def keys(self):
        return [r[0] for r in self.db.execute("select branch_id from studios")]

    def tokens(self):
        """(token, key, customer) for every role link of every studio."""
        out = []
        for key, data in self.db.execute(
            "select branch_id, json_extract(data, '$.tokens') from studios"
        ):
            out += [(t, key, c) for c, t in json.loads(data).items()]
        return out

    def expire(self, before):
        with self.db:
            return self.db.execute(
                "delete from studios where json_extract(data, '$.created') < ?",
                (before,),
            ).rowcount

    def read(self, b):
        return json.loads(
            self.db.execute(
                "select data from studios where branch_id=?", (b,)
            ).fetchone()[0]
        )

    def save(self, d):
        with self.db:
            self.db.execute(
                "update studios set data=? where branch_id=?",
                (json.dumps(d), d.get("key", d["branch_id"])),
            )

    def close(self):
        self.db.close()
        self.guard.close()
