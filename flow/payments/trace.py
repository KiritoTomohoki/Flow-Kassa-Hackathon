"""Opt-in demonstration events without links, contacts or raw provider payloads."""

import hashlib
import logging
import os
import time
from pathlib import Path

from .errors import PaymentError

LOG = logging.getLogger("flow.payments.trace")


class PrivateTrace(logging.FileHandler):
    def _open(self):
        fd = os.open(self.baseFilename, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        if os.fstat(fd).st_mode & 0o077:
            os.close(fd)
            raise PaymentError("Payment trace file must have permissions 0600")
        return os.fdopen(fd, "a", encoding="utf-8")


def configure_trace(path, db_path):
    if not path:
        return
    target = Path(path)
    if target.resolve() == Path(db_path).resolve() or (
        target.exists() and Path(db_path).exists() and target.samefile(db_path)
    ):
        raise PaymentError("Payment trace and database require separate files")
    if any(getattr(h, "baseFilename", None) == str(target.resolve()) for h in LOG.handlers):
        return
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    handler = PrivateTrace(target)
    fmt = logging.Formatter("%(asctime)sZ %(message)s", "%Y-%m-%dT%H:%M:%S")
    fmt.converter = time.gmtime
    handler.setFormatter(fmt)
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


def record(tool, result, provider_id, *, live):
    if live:
        alias = hashlib.sha256(provider_id.encode()).hexdigest()[:10]
        LOG.info("mode=mcp tool=%s ref=%s %s", tool, alias, result)
