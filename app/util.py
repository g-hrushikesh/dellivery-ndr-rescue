import hashlib, logging, os, re
from datetime import datetime, timedelta, timezone, date

IST = timezone(timedelta(hours=5, minutes=30))
DIGITS = str.maketrans("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯", "01234567890123456789")

def today() -> date:
    fake = os.getenv("FAKE_TODAY")  # tests and eval only
    return date.fromisoformat(fake) if fake else datetime.now(IST).date()

def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()

def mask(text: str, names=(), min_digits=3) -> str:
    """Remove phones, pincodes, emails, house/address numbers and names."""
    t = str(text).translate(DIGITS)
    t = re.sub(r"[\w.+-]+@[\w-]+\.\w+", "[EMAIL]", t)
    t = re.sub(r"\+?\d[\d\s-]{8,}\d", "[PHONE]", t)
    t = re.sub(r"\d{%d,}" % min_digits, "[NUM]", t)
    for n in names:
        for part in str(n or "").split():
            if len(part) > 2:
                t = re.sub(re.escape(part), "[NAME]", t, flags=re.I)
    return t

class _Masked(logging.Filter):
    def filter(self, record):
        record.msg, record.args = mask(record.getMessage(), min_digits=5), ()
        return True

log = logging.getLogger("ndr")
if not log.handlers:
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h); log.addFilter(_Masked()); log.setLevel(os.getenv("LOG_LEVEL", "INFO"))
