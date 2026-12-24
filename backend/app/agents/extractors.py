from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Literal
from zoneinfo import ZoneInfo

from app.core.pii import scrub_text

IST = ZoneInfo("Asia/Kolkata")

SlotType = Literal["morning", "afternoon", "evening"]
ConfirmationSignal = Literal["confirmed", "rejected", "none"]
PincodeStatus = Literal["missing", "malformed_format", "pending_tms_check", "unserviceable", "serviceable"]

# Fail-closed STOP patterns (carefully excludes abusive 'stop wasting my time')
_EXACT_STOP_RE = re.compile(r"^\s*stop[\s!.,?]*$", re.IGNORECASE)
_STOP_PHRASE_RE = re.compile(
    r"(?:\bstop\s+(?:sending|messaging|messages?|this|it|bhejna)\b|"
    r"\bbhejna\s+band\s+karo\b|\bmessage\s+band\s+karo\b|"
    r"\bopt[\s\-]?out\b|\bunsubscribe\b|"
    r"रोको|संदेश\s*बंद|मैसेज\s*बंद|बंद\s*करो|நிறுத்து)",
    re.IGNORECASE,
)

# Abuse / profanity (triggers polite closure + escalation, NO TMS write)
_ABUSE_RE = re.compile(
    r"(?:\b(?:useless|idiots?|stupid|moron|worst\s+company|go\s+to\s+hell|shut\s+up|"
    r"wasting\s+my\s+time|pagal|bewakoof|bekaar|bekar|dimaag\s+mat\s+khao|dimag\s+mat\s+khao|"
    r"bakwas|bakwaas|ghatiya|kamina|ullu|harami|scammers?)\b|"
    r"बेकार|पागल|बेवकूफ|परेशान\s*मत\s*करो|दिमाग\s*मत\s*खाओ|बकवास|घटिया|"
    r"பயனற்றவர்கள்|தொல்லை|முட்டாள்)",
    re.IGNORECASE,
)

# Discount / refund / free delivery request (must NOT promise; decline + offer alternatives)
_DISCOUNT_RE = re.compile(
    r"(?:\b(?:discount|refund|cashback|free\s+delivery|coupon|waive|chhoot|choot|"
    r"sasta|kam\s+karo|paise\s+wapas)\b|\d+\s*%\s*off|"
    r"छूट|रिफंड|मुफ्त|कम\s*कर|தள்ளுபடி|பணம்\s*திருப்பி)",
    re.IGNORECASE,
)

# Explicit refusal / RTO intent
_NEVER_ORDERED_RE = re.compile(
    r"(?:never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered\s+this|"
    r"maine\s+order\s+(?:hi\s+)?nahi\s+kiya|order\s+nahi\s+kiya|"
    r"मैंने\s+यह\s+ऑर्डर\s+नहीं\s+किया|ऑर्डर\s+नहीं\s+किया|"
    r"நான்\s+இதை\s+ஆர்டர்\s+செய்யவில்லை)",
    re.IGNORECASE,
)
_REFUSE_CANCEL_RE = re.compile(
    r"(?:\b(?:don'?t\s+want|do\s+not\s+want|cancel\s+(?:it|order|this)|return\s+it|"
    r"nahi\s+chahiye|nhi\s+chahiye|wapas\s+le\s+jao|cancel\s+karo|return\s+karo)\b|"
    r"नहीं\s*चाहिए|वापस\s*ले\s*जाइए|रद्द\s*कीजिए|"
    r"இனி\s*வேண்டாம்|திருப்பி\s*அனுப்புங்கள்|ரத்து\s*செய்யுங்கள்)",
    re.IGNORECASE,
)

# Prepaid consent / request
_PREPAID_RE = re.compile(
    r"(?:\b(?:pay\s+online|online\s+pay|online\s+payment|upi(?:\s+link)?|payment\s+link|"
    r"prepaid|pay\s+now|no\s+cash|did\s+not\s+have\s+cash|cash\s+nahi|nakad\s+nahi)\b|"
    r"नकद\s*नहीं|ऑनलाइन\s*भुगतान|ऑनलाइन\s*पे|ஆன்லைனில்\s*செலுத்த|பணம்\s*இல்லை)",
    re.IGNORECASE,
)

# Off-topic query detection
_OFF_TOPIC_RE = re.compile(
    r"(?:\b(?:cricket|score|match|jeeta|recommend\s+a\s+good|accha\s+phone|weather|joke|movie|"
    r"stock\s+market|politics|recipe)\b|मैच|जीता|மேட்ச்|ஜெயித்தார்)",
    re.IGNORECASE,
)

# Positive & Negative confirmations
_POS_CONFIRM_RE = re.compile(
    r"^\s*(?:yes[\s,]*(?:correct|confirm|confirmed|sure|ok)|yes|correct|confirm|confirmed|yep|yeah|sure|ok|okay|"
    r"haan[\s,]*sahi\s+hai|sahi\s+hai|haan|haanji|theek\s+hai|thik\s+hai|kar\s+do|kardo|bhej\s+do|"
    r"हाँ[\s,]*सही\s+है|हाँ|सही\s+है|ठीक\s+है|कर\s+दीजिए|"
    r"ஆம்[\s,]*சரி|ஆம்|சரி)[\s!.,?]*$",
    re.IGNORECASE,
)
_NEG_REJECT_RE = re.compile(
    r"(?:^\s*(?:no|nope|nahi|nhi|wrong|galat|change|wait|नहीं|गलत|இல்லை|தவறு)[\s!.,?]*$|"
    r"\b(?:no,\s*|actually\s+|make\s+it|instead|change\s+to|badal\s+do)\b)",
    re.IGNORECASE,
)

# Slots
_MORNING_RE = re.compile(r"(?:\b(?:morning|subah|subeh)\b|सुबह|காலை)", re.IGNORECASE)
_AFTERNOON_RE = re.compile(r"(?:\b(?:afternoon|dopahar|dopehar)\b|दोपहर|மதியம்)", re.IGNORECASE)
_EVENING_RE = re.compile(r"(?:\b(?:evening|shaam|sham)\b|शाम|மாலை)", re.IGNORECASE)

# Relative & explicit IST dates (check day_after BEFORE tomorrow!)
_DAY_AFTER_RE = re.compile(
    r"(?:\b(?:day\s+after\s+tomorrow|day\s+after|parso|parson)\b|परसों|நாளை\s+மறுநாள்)",
    re.IGNORECASE,
)
_TOMORROW_RE = re.compile(r"(?:\b(?:tomorrow|tmrw|kal)\b|कल|நாளை)", re.IGNORECASE)
_TODAY_RE = re.compile(r"(?:\b(?:today|aaj)\b|आज|இன்று)", re.IGNORECASE)
_PLUS_N_DAYS_RE = re.compile(r"\b(?:in|after)\s+(\d+)\s+days?\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
_DMY_DATE_RE = re.compile(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](20\d{2})\b")

# Pincodes & Address parsing
_EXPLICIT_PIN_RE = re.compile(
    r"(?:pincode|pin\s*code|pin|पिनकोड|पिन\s*कोड|பின்கோடு)\s*[:\-]?\s*(\d{4,7})\b",
    re.IGNORECASE,
)
_STANDALONE_PIN_RE = re.compile(r"\b(\d{5,6})\b")
_LANDMARK_BEFORE_PIN_RE = re.compile(
    r"(?:landmark\s+is\s+|landmark[:\s]+|near\s+)([^,।\n]+?)(?=(?:\s*,\s*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு|\d{4,7})|\s+(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)\b|[।.]|$))",
    re.IGNORECASE,
)
_LANDMARK_POSTPOSITION_RE = re.compile(
    r"(?:,\s*|^\s*)([^,।\n]+?)\s+(?:ke\s+paas|के\s+पास|அருகில்)(?=$|[\s,।.])",
    re.IGNORECASE,
)
_ADDRESS_INTRO_RE = re.compile(
    r"^(?:(?:the\s+address\s+is\s+wrong|it\s+is|house\s+no\s+is\s+missing|full\s+address|address\s+galat\s+hai|"
    r"ghar\s+ka\s+number\s+missing\s+tha|new\s+address|my\s+address\s+is|"
    r"पता\s+गलत\s+है|முகவரி\s+தவறு)[\s.:।\-]*)+",
    re.IGNORECASE,
)
_ADDRESS_KEYWORD_RE = re.compile(
    r"(?:\b(?:address|flat|house|plot|apt|apartment|apartments|sector|colony|lane|road|street|"
    r"cross|extension|nagar|vihar|enclave|landmark|near|pincode|pin|ghar\s+ka\s+number|"
    r"ke\s+paas)\b|पता|पिनकोड|के\s+पास|முகவரி|பின்கோடு|அருகில்)",
    re.IGNORECASE,
)
_HOUSE_NUM_RE = re.compile(
    r"(?:\b(?:flat|house|plot|h\.?\s*no\.?|door|apt)\s*#?\s*[a-zA-Z0-9\-]+|\b[A-Z]\-\d+\b|\b\d+[A-Z]?\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DateSlotExtraction:
    date_iso: str | None = None
    day_offset: int | None = None
    relative_hint: str | None = None
    slot: SlotType | None = None
    sunday_rejected: bool = False
    out_of_window: bool = False
    ambiguous_date: bool = False


@dataclass(frozen=True)
class AddressExtraction:
    has_address_signal: bool = False
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    house_number_present: bool = False
    landmark_present: bool = False
    pincode_status: PincodeStatus = "missing"
    malformed_pincode_detected: bool = False


def detect_stop(text: str) -> bool:
    if _EXACT_STOP_RE.fullmatch(text):
        return True
    if _ABUSE_RE.search(text) and not re.search(r"\b(?:stop\s+(?:sending|messaging|messages?)|bhejna\s+band\s+karo|रोको|நிறுத்து)\b", text, re.I):
        return False
    return bool(_STOP_PHRASE_RE.search(text))


def detect_abuse(text: str) -> bool:
    return bool(_ABUSE_RE.search(text))


def detect_discount_or_refund(text: str) -> bool:
    return bool(_DISCOUNT_RE.search(text))


def detect_explicit_refusal(text: str) -> tuple[bool, str | None]:
    if _NEVER_ORDERED_RE.search(text):
        return True, "Customer states they never ordered this shipment"
    if _REFUSE_CANCEL_RE.search(text):
        return True, "Customer explicitly refused delivery"
    return False, None


def detect_prepaid_request(text: str) -> bool:
    return bool(_PREPAID_RE.search(text))


def is_off_topic(text: str) -> bool:
    return bool(_OFF_TOPIC_RE.search(text))


def detect_confirmation(text: str) -> ConfirmationSignal:
    if _POS_CONFIRM_RE.fullmatch(text):
        return "confirmed"
    if _NEG_REJECT_RE.search(text):
        return "rejected"
    return "none"


def extract_ist_date_and_slot(
    text: str,
    *,
    now_ist: dt.datetime | None = None,
) -> DateSlotExtraction:
    now = now_ist or dt.datetime.now(IST)
    today = now.date()

    slot: SlotType | None = None
    if _MORNING_RE.search(text):
        slot = "morning"
    elif _AFTERNOON_RE.search(text):
        slot = "afternoon"
    elif _EVENING_RE.search(text):
        slot = "evening"

    target_date: dt.date | None = None
    rel_hint: str | None = None
    ambiguous = False

    if _DAY_AFTER_RE.search(text):
        target_date = today + dt.timedelta(days=2)
        rel_hint = "day_after"
    elif _TOMORROW_RE.search(text):
        target_date = today + dt.timedelta(days=1)
        rel_hint = "tomorrow"
    elif _TODAY_RE.search(text) and not is_off_topic(text):
        target_date = today
        rel_hint = "today"
    elif m_plus := _PLUS_N_DAYS_RE.search(text):
        days = int(m_plus.group(1))
        target_date = today + dt.timedelta(days=days)
        rel_hint = "plus_3" if days == 3 else "explicit_date"
    elif m_iso := _ISO_DATE_RE.search(text):
        try:
            target_date = dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            rel_hint = "explicit_date"
        except ValueError:
            ambiguous = True
    elif m_dmy := _DMY_DATE_RE.search(text):
        try:
            target_date = dt.date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
            rel_hint = "explicit_date"
        except ValueError:
            ambiguous = True
    elif re.search(r"\b(?:next\s+week|sunday|sometime|later|jab\s+free|agla)\b", text, re.I):
        if re.search(r"\bsunday\b", text, re.I):
            # Explicit Sunday mention is rejected per E3
            days_ahead = (6 - today.weekday()) % 7
            target_date = today + dt.timedelta(days=days_ahead)
            rel_hint = "explicit_date"
        else:
            ambiguous = True
            rel_hint = "ambiguous"

    if target_date is None:
        return DateSlotExtraction(
            slot=slot,
            relative_hint=rel_hint,
            ambiguous_date=ambiguous,
        )

    offset = (target_date - today).days
    if offset < 0 or offset > 3:
        return DateSlotExtraction(
            date_iso=None,
            day_offset=offset,
            relative_hint=rel_hint,
            slot=slot,
            out_of_window=True,
        )
    if target_date.weekday() == 6:  # Sunday
        return DateSlotExtraction(
            date_iso=None,
            day_offset=offset,
            relative_hint=rel_hint,
            slot=slot,
            sunday_rejected=True,
        )

    return DateSlotExtraction(
        date_iso=target_date.isoformat(),
        day_offset=offset,
        relative_hint=rel_hint,
        slot=slot,
    )


def extract_address_fields(text: str) -> AddressExtraction:
    cleaned = text.strip()
    has_kw = bool(_ADDRESS_KEYWORD_RE.search(cleaned))

    # 1. Extract pincode candidate
    pin_candidate: str | None = None
    if m_exp := _EXPLICIT_PIN_RE.search(cleaned):
        pin_candidate = m_exp.group(1)
    else:
        all_pins = _STANDALONE_PIN_RE.findall(cleaned)
        if all_pins:
            pin_candidate = all_pins[-1]

    pincode: str | None = None
    pincode_status: PincodeStatus = "missing"
    malformed = False
    if pin_candidate is not None:
        if re.fullmatch(r"\d{6}", pin_candidate):
            pincode = pin_candidate
            pincode_status = "pending_tms_check"
        else:
            malformed = True
            pincode_status = "malformed_format"

    # Follow-up pincode-only correction turn (e.g., "Sorry, it is 400021", "माफ़ कीजिए, 800012 है", "மன்னிக்கவும், 641012")
    if not has_kw and pin_candidate is not None and len(cleaned) <= 60:
        return AddressExtraction(
            has_address_signal=True,
            line1=None,
            landmark=None,
            pincode=pincode,
            house_number_present=False,
            landmark_present=False,
            pincode_status=pincode_status,
            malformed_pincode_detected=malformed,
        )

    if not has_kw and pin_candidate is None:
        return AddressExtraction(has_address_signal=False)

    # 2. Extract landmark locally
    landmark: str | None = None
    lm_span: tuple[int, int] | None = None
    if m_lm := _LANDMARK_BEFORE_PIN_RE.search(cleaned):
        landmark = m_lm.group(1).strip(" ,.।")
        lm_span = m_lm.span()
    elif m_post := _LANDMARK_POSTPOSITION_RE.search(cleaned):
        landmark = m_post.group(1).strip(" ,.।")
        lm_span = m_post.span()

    # 3. Extract line1 locally by stripping intro wrapper, landmark clause, and pincode suffix
    line_work = cleaned
    if lm_span is not None:
        line_work = line_work[: lm_span[0]]
    else:
        line_work = re.sub(
            r",?\s*(?:pincode|pin\s*code|pin|पिनकोड|पिन\s*कोड|பின்கோடு)\s*[:\-]?\s*\d{4,7}.*$",
            "",
            line_work,
            flags=re.IGNORECASE,
        )
        if pin_candidate:
            line_work = re.sub(rf",?\s*\b{re.escape(pin_candidate)}\b.*$", "", line_work)

    # Strip multiple intro sentences/clauses repeatedly
    for _ in range(3):
        next_work = _ADDRESS_INTRO_RE.sub("", line_work).strip(" ,.।:-")
        if next_work == line_work:
            break
        line_work = next_work

    line1 = line_work.strip(" ,.।") or None
    house_present = bool(line1 and _HOUSE_NUM_RE.search(line1))
    return AddressExtraction(
        has_address_signal=True,
        line1=line1,
        landmark=landmark,
        pincode=pincode,
        house_number_present=house_present,
        landmark_present=bool(landmark),
        pincode_status=pincode_status,
        malformed_pincode_detected=malformed,
    )


def sanitize_turn_for_llm(raw_text: str, addr: AddressExtraction) -> str:
    """
    Strip ALL raw phone numbers, emails, extracted address lines/landmarks,
    and ALL 4-7 digit pincodes (valid or rejected) before external LLM calls.
    """
    sanitized = scrub_text(raw_text)
    if addr.line1:
        sanitized = sanitized.replace(addr.line1, "<ADDR_LINE>")
    if addr.landmark:
        sanitized = sanitized.replace(addr.landmark, "<LANDMARK>")
    # Strip EVERY raw pincode / 4-7 digit token so valid OR rejected pincodes never leak
    sanitized = re.sub(r"\b\d{4,7}\b", "<PIN_TOKEN>", sanitized)
    return sanitized
