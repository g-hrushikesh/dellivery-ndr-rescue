"""Deterministic understanding of customer messages in en / hinglish / hi / ta."""
import re
from datetime import timedelta
from .util import DIGITS, today

def has(t, latin=None, indic=()):
    # \b is unreliable after Devanagari/Tamil vowel signs, so Indic terms are substrings.
    return bool(latin and re.search(rf"\b(?:{latin})\b", t)) or any(w in t for w in indic)

HINGLISH = (r"hai|haan|nahi|nahin|kal|parso|aaj|ghar|pe|tha|theek|bhej|karo|kar|sakta|chahiye|aa|jao|mein|ko|"
            r"lunga|doh|toh|mat|kyun|kya|wapas|galat|subah|shaam|dopahar|sahi|bhaiya|batao|accha|tum|ho")

def language(text, current):
    if re.search(r"[\u0B80-\u0BFF]", text): return "ta"
    if re.search(r"[\u0900-\u097F]", text): return "hi"
    words = re.findall(r"[a-z]+", text.lower())
    hits = sum(bool(re.fullmatch(HINGLISH, w)) for w in words)
    if hits >= 2 or (hits and len(words) <= 3): return "hinglish"
    if len(words) >= 3 and not hits: return "en"
    return current  # "STOP", "ok", a bare pincode: keep what we had

def is_stop(t):
    bare = re.sub(r"[^\w\u0900-\u097F\u0B80-\u0BFF ]", "", t).strip()
    return bare in ("stop", "स्टॉप", "stop please", "please stop") or has(
        t, r"stop (?:sending|messaging|msg|texting|contacting|these messages|bhejna)|unsubscribe|opt ?out|"
           r"(?:message|msg) (?:mat bhejo|band karo)|(?:don'?t|do not) (?:message|text|contact) me",
        ("मैसेज मत", "संदेश मत", "मैसेज भेजना बंद", "மெசேஜ் அனுப்பாத", "செய்தி அனுப்பாத"))

def is_abuse(t):
    return has(t, r"idiots?|useless|stupid|worst|go to hell|bloody|fuck\w*|shit|bekaar|bekar|pagal|dimaag mat|"
                  r"chutiya|bakwas|harass\w*", ("बेकार", "परेशान मत", "पागल", "பயனற்ற", "தொல்லை"))

def is_yes(t):
    return not is_no(t) and has(t, r"yes|yeah|yep|yup|ok|okay|correct|right|confirm(?:ed)?|sure|haan|han|sahi|theek|thik|done",
                                ("हाँ", "हां", "सही", "ठीक", "ஆம்", "ஆமா", "சரி", "👍"))

def is_no(t):
    return has(t, r"no|nope|not|wrong|incorrect|nahi|nahin|galat|mat", ("नहीं", "गलत", "இல்லை", "தவறு", "வேண்டாம்"))

def strip_negated_days(t):
    """'kal nahi, parso' or 'not today' must not read as a request for kal/today."""
    t = re.sub(r"\b(?:not|can'?t|cannot)\s+(?:on\s+)?(?:today|tomorrow)\b", " ", t)
    t = re.sub(r"\b(?:aaj|kal|today|tomorrow)\s+(?:nahi|nahin|nhi|mat)\b", " ", t)
    return re.sub(r"(?:आज|कल)\s*(?:नहीं|मत)|(?:இன்று|நாளை)\s*(?:வேண்டாம்|இல்லை)", " ", t)

WEEKDAYS = [("monday", "सोमवार", "திங்கள்"), ("tuesday", "मंगलवार", "செவ்வாய்"), ("wednesday", "बुधवार", "புதன்"),
            ("thursday", "गुरुवार", "வியாழன்"), ("friday", "शुक्रवार", "வெள்ளி"), ("saturday", "शनिवार", "சனி"),
            ("sunday", "रविवार", "ஞாயிறு")]

def parse_day(t):
    now = today()
    if has(t, r"day after(?: tomorrow)?|parso|parson", ("परसों", "மறுநாள்")): return now + timedelta(2)
    if has(t, r"tomorrow|tmrw|tmr|kal", ("कल", "நாளை")): return now + timedelta(1)
    if has(t, r"today|aaj", ("आज", "இன்று", "இன்னைக்கு")): return now
    for i, names in enumerate(WEEKDAYS):
        if has(t, names[0], names[1:]): return now + timedelta((i - now.weekday()) % 7)
    m = re.search(r"\b(?:in|after)\s+(\d)\s+days?\b|\b(\d)\s+din\b", t)
    if m: return now + timedelta(int(m.group(1) or m.group(2)))
    m = re.search(r"\b([0-3]?\d)\s*(?:st|nd|rd|th|tarikh|तारीख|dec\w*|jan\w*)(?![a-z])", t)
    if m:
        for d in range(0, 40):
            if (now + timedelta(d)).day == int(m.group(1)): return now + timedelta(d)
    return None

def parse_slot(t):
    if has(t, r"morning|subah|subha", ("सुबह", "காலை")): return "morning"
    if has(t, r"afternoon|after lunch|noon|dopahar|dopeher", ("दोपहर", "மதியம்", "பிற்பகல்")): return "afternoon"
    if has(t, r"evening|shaam|sham|night", ("शाम", "மாலை", "சாயங்காலம்")): return "evening"
    m = re.search(r"\b(\d{1,2})\s*(am|pm|baje|बजे)", t)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" or int(m.group(1)) < 7 else 0)
        return "morning" if h < 12 else "afternoon" if h < 16 else "evening"
    return None

PIN = re.compile(r"(?<![\d-])(\d{3} \d{3}|\d{5,7})(?![\d-])")
ADDR_WORDS = (r"address|addr|flat|house|plot|sector|lane|road|street|nagar|colony|apartments?|floor|block|"
              r"cross|layout|society|landmark|pin ?code|pin|pata|makaan", ("पता", "पिनकोड", "मकान", "முகவரி", "பின்கோடு"))
NEAR = [r"\b(?:near|opp(?:osite)?\.?|behind|next to|landmark:?)\s+(.+)",
        r"(.+?)\s+(?:ke paas|ke pass|ke saamne|ke samne|ke peeche|के पास|के सामने|के पीछे|அருகில்|அருகே|எதிரில்)"]
LEAD = (r"^.*?(?:address is wrong\.?\s*it is|full address\s*:|correct address is|new address is|address galat hai\.?|"
        r"number missing tha\.?|पता गलत है[।.]?|முகவரி தவறு\.?|address\s*:)\s*")

def parse_address(text):
    raw = text.translate(DIGITS).strip()
    pins = PIN.findall(raw)
    pin = pins[-1].replace(" ", "") if pins else None
    body = re.sub(LEAD, "", raw, flags=re.I)
    body = re.sub(r"(?:pin\s?code|pin|पिनकोड|पिन|பின்கோடு)\s*(?:is|hai|:|-)?\s*(?=\d|$)", "", body, flags=re.I)
    body = PIN.sub("", body)
    landmark, parts = None, []
    for seg in (s.strip(" .।-") for s in re.split(r"[,\n;।]", body)):
        if not seg: continue
        for rx in NEAR:
            m = re.search(rx, seg, re.I)
            if m:
                landmark = m.group(1).strip(" .")
                seg = seg[:m.start()].strip(" .-")
                break
        if seg and not re.fullmatch(r"(?:sorry|it is|it's|hai|है|மன்னிக்கவும்|माफ़ कीजिए)", seg, re.I):
            parts.append(seg)
    line1 = ", ".join(parts)
    if not (re.search(r"\d", line1) and (len(parts) > 1 or has(line1.lower(), *ADDR_WORDS))): line1 = None
    return {"line1": line1, "landmark": landmark, "pincode": pin}

def understand(text):
    t = strip_negated_days(text.translate(DIGITS).lower().strip())
    out = {"intent": "unknown", "day": parse_day(t), "slot": parse_slot(t), "addr": parse_address(text)}
    a = out["addr"]
    addressy = bool(a["pincode"] or a["line1"]) or has(t, r"wrong address|address (?:is )?(?:wrong|galat|change\w*|missing)",
                                                      ("पता गलत", "पता बदल", "முகவரி தவறு", "முகவரி மாற"))
    if has(t, r"discount|refund|cash ?back|free delivery|chhoot|\d+ ?% off", ("छूट", "रिफंड", "डिस्काउंट", "தள்ளுபடி", "ரீஃபண்ட்")):
        out["intent"] = "money"
    elif has(t, r"pay(?:ment)? online|online (?:pay\w*)|upi|prepaid|pay now|payment link|gpay|phonepe|paytm",
             ("ऑनलाइन", "यूपीआई", "ஆன்லைன"))  or has(t, r"pay .{0,20}online|online .{0,10}(?:de|kar)\b|gpay se", ("GPay",)):
        out["intent"] = "prepaid"
    elif has(t, r"don'?t want|do not want|return (?:it|this|the)|cancel\w*|never ordered|(?:didn'?t|did not|not) order\w*|"
                r"nahin? (?:chahiye|lena)|send (?:it )?back|wapas (?:le|bhej)\w*|order (?:hi )?nahin?",
             ("ऑर्डर नहीं", "आर्डर नहीं", "नहीं चाहिए", "नहीं लेना", "வேணாம்", "वापस ले", "वापस भेज", "रद्द", "कैंसल",
              "ஆர்டர் செய்யவில்லை", "ரத்து", "வேண்டாம்", "திருப்பி அனுப்ப")) \
            and not has(t, r"(?:don'?t|do not) cancel|cancel (?:mat|nahi)", ("रद्द मत", "रद्द न")):
        out["intent"] = "rto"
    elif addressy:
        out["intent"] = "address"
    elif has(t, r"match|cricket|score|recommend|good phone|accha phone|weather|joke|movie", ("मैच", "மேட்ச்")):
        out["intent"] = "offtopic"
    elif has(t, r"human|real person|talk to (?:a |some)\w+|customer care|call me|insaan se", ("कॉल कर", "அழைக்கவும்")):
        out["intent"] = "human"
    elif out["day"] or out["slot"] or has(t, r"deliver\w*|reschedule|send (?:it )?again|bhej do|aa jao",
                                           ("भेज दीजिए", "भेज दो", "आ जाइए", "आ जाना", "அனுப்புங்கள்", "வாருங்கள்", "வாங்க")):
        out["intent"] = "reattempt"
    return out
