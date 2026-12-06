from datetime import timedelta

from contracts.flow_v1 import Calendar, Clarification, Intent, Slot

from .store import dt, event, now, rub, span, stamp, uid


def free(d, a, z):
    return all(
        x["status"] == "canceled" or z <= x["start"] or a >= x["end"]
        for x in d["bookings"]
    )


def calendar(d, c, preview=False):
    def slot(x):
        return Slot("white", x["start"], x["end"])

    current = next(
        (
            slot(x)
            for x in d["bookings"]
            if x["id"] == "current" and x["customer_id"] == c
        ),
        None,
    )
    old = next(x for x in d["bookings"] if x["id"] == "old")
    openings = []
    if preview:
        openings = [slot(old)]
    elif old["status"] == "canceled":
        a = dt(old["start"])
        while a < dt(old["end"]):
            z = a + timedelta(hours=1)
            if a > now() and free(d, stamp(a), stamp(z)):
                start = (
                    openings.pop().start
                    if openings and openings[-1].end == stamp(a)
                    else stamp(a)
                )
                openings.append(Slot("white", start, stamp(z)))
            a = z
    return Calendar(
        d["timezone"],
        d["hourly"],
        d["deposit_percent"],
        ["white"],
        current,
        openings,
        [m["text"] for m in d["messages"] if m["customer_id"] == c][-8:],
    )


def price(d, cal, i, s):
    if type(i.hours) != int or not 1 <= i.hours <= 3 or i.kind not in ("extend", "new"):
        return
    if i.feature and i.feature not in cal.features:
        return
    if s.room_id != "white" or not any(
        o.start <= s.start < s.end <= o.end for o in cal.openings
    ):
        return
    a, z = dt(s.start), dt(s.end)
    if (
        stamp(a) != s.start
        or stamp(z) != s.end
        or a.minute
        or a.second
        or z - a != timedelta(hours=i.hours)
    ):
        return
    if a < dt(i.earliest) or (i.latest_end and z > dt(i.latest_end)):
        return
    if i.kind == "extend" and (not cal.current or s.start != cal.current.end):
        return
    total = d["hourly"] * i.hours
    if i.budget is not None and (type(i.budget) != int or total > i.budget):
        return
    return total, total if i.kind == "extend" else total * d["deposit_percent"] // 100


async def match(d, agent, context):
    wanted = set()
    for c, raw in d["queue"].items():
        cal = calendar(d, c)
        if not cal.openings:
            continue
        intent = Intent(**raw)
        proposals = await agent.propose(context(c), intent, cal)
        if isinstance(proposals, Clarification):
            m = next(m for m in reversed(d["messages"]) if m["customer_id"] == c)
            if m["reply"] != proposals.question:
                event(d, "agent", "Предложение не отправлено: " + proposals.question, c)
            m["reply"] = proposals.question
            continue
        for p in proposals:
            s = p.slot
            amounts = price(d, cal, intent, s)
            if not amounts:
                continue
            total, due = amounts
            # Prefer earlier customers while inviting compatible neighbours.
            if any(
                o["id"] in wanted and s.start < o["end"] and s.end > o["start"]
                for o in d["offers"]
            ):
                continue
            fields = dict(
                branch_id=d["branch_id"],
                customer_id=c,
                start=s.start,
                end=s.end,
                total=total,
                due=due,
                source_id="old",
            )
            offer = next(
                (
                    o
                    for o in d["offers"]
                    if o["status"] == "open"
                    and all(o[k] == v for k, v in fields.items())
                ),
                None,
            )
            if not offer:
                offer = dict(**fields, id=uid(), reason=p.reason, status="open")
                d["offers"].append(offer)
                event(
                    d,
                    "offer",
                    f"Предложено {span(d, offer)} за {rub(total)}, сейчас к оплате "
                    f"{rub(due)}. Почему: {p.reason}",
                    c,
                )
            wanted.add(offer["id"])
            break
    for o in d["offers"]:
        if o["status"] == "open" and o["id"] not in wanted:
            o["status"] = "closed"
    d["dirty"] = False


def report(d):
    old = d["bookings"][1]
    rows = [
        dict(
            x,
            balance=x["total"] - x["received"],
            seconds_to_paid=int(
                (dt(x["paid_at"]) - dt(old["canceled_at"])).total_seconds()
            ),
        )
        for x in d["bookings"]
        if x["source_id"] and x["status"] == "confirmed"
    ]

    def hours(x):
        return int((dt(x["end"]) - dt(x["start"])).total_seconds() / 3600)

    return dict(
        hours=sum(map(hours, rows)),
        released_hours=hours(old) if old["status"] == "canceled" else 0,
        **{k: sum(x[k] for x in rows) for k in ["total", "received", "balance"]},
        refunded=sum(r["amount"] for r in d["refunds"] if r["status"] == "succeeded"),
        rows=rows,
        refunds=d["refunds"],
    )
