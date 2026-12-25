"""Understand a filing from its heading, its subject line and its opening lines. Plain word matching, no AI.

Headings hide a lot: on 24 Dec 2026 CSB Bank reported a cyberattack under "Updates", and Devyani's finance chief
resigned under "Change in Management".
"""

import html
import re
import unicodedata
from dataclasses import dataclass

from stocklead.documents import first, order_amount

READ_CHARACTERS = 9000
# Some PDF fonts join letters into one odd character: "InƟmaƟon" is "Intimation".
_JOINED = str.maketrans({"Ɵ": "ti", "ƞ": "tf", "Ʃ": "tt", "ƫ": "tti", "Ō": "ft", "\u00ad": "", "\u200b": ""})
# "Under Regulation 30 of the SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015" is on nearly every
# filing. It says nothing about the news, and the word SEBI in it must not look like SEBI taking action.
_LEGAL = [re.compile(p, re.I) for p in (
    r"\(\s*(?:[\w ]{0,40}\s)?[\"“”'‘’]+[^\"“”()]{0,60}[\"“”'‘’]+\s*\)",  # (“the Company”)
    r"(?:sebi|securities\s+(?:and\s+)?exchange\s+board\s+of\s+india)\s*\(\s*(?:lodr|listing|pit|prohibition|substantial|depositor|buy|issue|share)[^.;()]{0,100}\)\s*(?:\(?\s*amendment\s*\)?\s*)?(?:regulations?|guidelines)?\s*,?\s*(?:\d{4})?",
    r"(?:sebi|securities\s+(?:and\s+)?exchange\s+board\s+of\s+india)\s+(?:lodr|listing|pit|sast)\b[^.;()]{0,70}?(?:regulations?,?\s*(?:\d{4})?|(?=\W))",
    r"\((?:lodr|listing obligations)[^)]{0,80}\)\s*(?:regulations?)?,?\s*(?:\d{4})?",
    r"(?:sebi\s+)?(?:master\s+)?circular\s+(?:no\.?|ref)?\s*[:.]?\s*(?:sebi\s*/|ho\s*/)\S*(?:\s+dated\s+\w+\s+\d{1,2},?\s+\d{4})?",
    r"(?:the\s+)?(?:sebi\s+)?listing\s+regulations?(?:,?\s*2015)?|\bsebi\s+regulations?\b",
    r"(?:(?:disclosures?|dislcosures?|intimation|information|announcement|updates?|compliance|submission)\s+)?(?:(?:under|pursuant to|in terms of|as per|in compliance with|in accordance with)\s+)(?:the\s+)?(?:provisions?\s+of\s+)?(?:regulations?|reg\.?)\s*[\d()\w]{1,8}(?:\s*(?:,|&|and)\s*\d[\d()\w]{0,7})*",
    r"\bregulations?\s*\d+\s*(?:\(\w+\)\s*)*",
    r"(?:read\s+(?:along\s+)?with|and)\s+(?:sub-?\s?para\s+\w+\s+of\s+)?(?:(?:para|part|clause)\s+\w+\s*(?:of|,)?\s*)*schedule\s+[ivx]+",
    r"\b(?:sub-?\s?)?para\s+\w+\s+of\s+(?:(?:para|part)\s+\w+\s*(?:of|,)?\s*)+(?:schedule\s+[ivx]+)?",
    r"\b(?:and|&)?\s*other\s+applicable\s+provisions(?:\s+of)?",
    r",?\s*as\s+amended(?:\s+from\s+time\s+to\s+time)?",
)]
_SUBJECT, _REFERENCE = (re.compile(
    rf"\b(?:{word})(?!\s*-\s*(?:para|clause|section|reg))\s*\.?\s*[:\-–]+\s*(.{{8,340}}?)(?=\s*(?:\bdear\b|\brespected\b|\b(?:ref(?:erence)?|sub(?:ject)?)\s*[.:]|\bpursuant\b|\bwith reference\b"
    r"|\bin (?:terms|compliance|accordance|continuation|furtherance)\b|\bwe (?:wish|would|hereby|are|refer)\b|\bthis is (?:to|in)\b|\bplease find\b|\bkindly\b|-{5}|$))", re.I) for word in (r"sub(?:ject)?|re|reg", "ref"))
_TOLD = re.compile(r"(?:inform(?:ed)?|intimated?|submit|attention|disclosure)(?:\s+(?:you|the (?:stock )?exchanges?|your (?:good )?(?:offices?|selves)))?\s*(?:that|about|regarding|the following)[,:]?\s+(.{20,300})", re.I)
_LEAD_IN = re.compile(r"^(?:\W|\d{1,2}(?:\(\d+\))? of the\b|today,? i\.?e\.?,?(?: on)? \w+, [\w ]+, \d{4}|\b(?:regulations?|2015|subject|disclosures?|dislcosures?|intimation|announcement|compliance|submission|updates?|dated?|of|for|on|the|under|to|and|read|with|in|respect|regarding|provisions?)\b(?!-))+", re.I)
_ADDRESS = re.compile(r"dalal street|^our (?:earlier|letter|intimation)|bandra|exchange plaza|phiroze|(?:listing|corporate|compliance) (?:department|services)|\bto,|scrip code|symbol\s*[-:]|isin\s*[-:]|date\s*:|[^\x00-\x7F‘’“”–—•₹®™éà]{4}", re.I)
_TITLED = re.compile(r"(?:press|media|news)\s+(?:release|statement)[^.“\"]{0,80}[“\"]([^”\"]{15,220})[”\"]", re.I)
_TRAILING = re.compile(r"(?:\W|\b(?:of|the|for|under|pursuant|to|by|in|and|with|as|-?\s*reg))+$", re.I)
_GENERIC = re.compile(r"(?:(?:revised|reporting|general|business|copy|a|other)\W+)*(?:press|media|news)?\W*(?:release|updates?|reporting|information|others?|disclosures?|statement)?\W*", re.I)
_MONEY = re.compile(r"(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d+)?)\s*(crores?|cr\b|lakhs?|lacs?|millions?|mn\b|billions?|bn\b)", re.I)
_UNITS = {"c": 1e7, "l": 1e5, "m": 1e6, "b": 1e9}
_DENIAL = re.compile(r"\b(?:baseless|unfounded|untrue|fabricated|factually incorrect|no truth|(?:is|are|as) (?:completely |totally |wholly )?(?:false|incorrect)"
                     r"|(?:categorically|strongly|hereby) (?:den(?:y|ies)|refutes?|rejects?))\b", re.I)
# Filings sent as data say what happened in these fields. Checked in order; {0} is the field's text.
_FIELDS = (
    ("NameOfAuthorityFromWhomActionsTakenOrOrdersPassed", "Order by {0}"),
    ("NameOfTheEntityAwardingTheOrdersOrContracts", "Order from {0}"),
    ("DetailsOfSettlementOfLitigation", "Court case settled: {0}"), ("DetailsOfChangeInLitigationStatus", "Court case: {0}"),
    ("DetailsOfDevelopmentInRelationToTheExistingProceedings", "Court case: {0}"),
    ("DetailsOfLitigationOrDisputeForWhichDisclosureIsBeingMade", "Court case: {0}"),
    ("TransactionCompleted", "{0}"), ("TransactionTerminated", "{0}"), ("TransactionModification", "{0}"),
    ("OtherUpdates", "{0}"), ("ReasonForDelay", "Delayed: {0}"),
    ("NameOfTheTargetEntity", "Acquisition of {0}"), ("NameOfTheIncorporatedEntity", "New company: {0}"),
    ("NameOfUnitOrDivisionOrSubsidiaryOfTheListedEntity", "Sale of {0}"), ("NameOfTheAmalgamatedEntity", "Merger of {0}"),
    ("NameOfEntitiesWithWhomAgreementOrJointVentureIsSigned", "Agreement with {0}"), ("DetailsOfExecutionOfAgreement", "{0}"),
    ("RemarksForWebsiteDissemination", "{0}"),
)
_ACTION_TEXT = ("TypeOfActionsTakenOrOrdersPassed", "NatureAndDetailsOfTheActionsTakenOrOrdersPassed",
                "BriefDetailsOfTheMaterialContentsOfTheCommunicationReceivedForActionsTakenOrOrdersPassed")


@dataclass(frozen=True)
class Reading:
    summary: str
    event: str | None  # a name from patterns.toml
    routine: bool
    amount: float | None  # rupees
    denial: bool  # the company says a report is false


def flat(text: str | None) -> str:
    text = unicodedata.normalize("NFKC", html.unescape((text or "")[:READ_CHARACTERS]).translate(_JOINED))
    text = re.sub(r"<[^<>]{1,40}>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def plain(text: str) -> str:
    """The same text without the names of laws."""
    for legal in _LEGAL:
        text = legal.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


class FilingReader:
    def __init__(self, patterns: list[dict], routine: list[str]):
        self._events = [(p["name"], [re.compile(w, re.I) for w in p["filing"]], re.compile(p["admits"], re.I) if "admits" in p else None)
                        for p in patterns if p.get("filing")]
        self._routine = re.compile("|".join(routine), re.I)

    def read(self, topic: str, body: str, text: str | None, fields: dict | None) -> Reading:
        text, body, fields = flat(text), flat(body), fields or {}
        subject = _subject(text)
        summary = _people(fields) or _from_fields(fields) or _title(f"{body} {text}") or _clean(subject) or _from_body(body, topic) or _opening_sentence(text) or topic
        if len(summary.split()) < 5 and text and not fields and (more := _opening_sentence(text)):
            summary = f"{summary}: {more}"  # "Cyber Incident" alone says too little
        told = " | ".join((topic, summary, plain(body), *(flat(first(fields[key]))[:400] for key in _ACTION_TEXT if key in fields)))
        event, admits = self._event(told)
        # Paperwork is judged by what the filing says it is, never by a phrase deep in its text.
        routine = event is None and bool(self._routine.search(f"{topic} | {summary} | {subject} | {body}"))
        if event is None and not routine:
            event, admits = self._event(f"{topic} | {plain(_opening(text))}")
        amount = order_amount(fields) or _penalty(fields)
        if amount is None and event == "order_win":  # the PDF often comes hours before the filing with the exact figure
            amount = spoken_amount(f"{summary} {_opening(text)}")
        denial = bool(_DENIAL.search(text)) and not (admits and admits.search(text))
        return Reading(_tidy(summary), event, routine, amount, denial)

    def _event(self, text: str) -> tuple[str | None, re.Pattern | None]:
        return next(((name, admits) for name, wanted, admits in self._events if all(p.search(text) for p in wanted)), (None, None))


def _people(fields: dict) -> str:
    """Who joined or left. A filing can list several people, so someone leaving is shown first."""
    names, roles, changes = (v if isinstance(v, list) else [v] for v in (
        fields.get(key) or [] for key in ("NameOfDesignatedPerson", "DesignationOfDesignatedPerson", "TypeOfChange")))
    if not names or not (len(names) == len(roles) == len(changes)):
        return ""
    people = sorted(zip(changes, roles, names), key=lambda p: "cessation" not in p[0].lower())
    reason = flat(first(fields.get("CategoryOfCessation")))
    change = reason if reason and "cessation" in people[0][0].lower() else people[0][0]
    change = "Change" if change.lower().startswith("other") else change
    more = f" and {len(people) - 1} more" if len(people) > 1 else ""
    return f"{change} of {people[0][1]} {people[0][2]}{more}"


def _from_fields(fields: dict) -> str:
    for key, words in _FIELDS:
        text = flat(first(fields.get(key)))
        if len(text) < 4 or re.match(r"(?:not applicable|nil|none|true|false)\b", text, re.I):
            continue
        if key == "NameOfTheEntityAwardingTheOrdersOrContracts" and (what := flat(first(fields.get("NatureOfOrdersOrContracts")))):
            text = f"{text}: {what}"
        return words.format(plain(text) if words == "{0}" else text)
    return ""


def _opening(text: str) -> str:
    greeting = re.search(r"\b(?:dear|respected)\s+(?:sirs?|madam|ma['’]?am)[\s/,&()s]*(?:sirs?|madam|ma['’]?am)?", text, re.I)
    start = greeting.end() if greeting else 0
    return text[start : start + 1100]


def _subject(text: str) -> str:
    found = _SUBJECT.search(text[:4000])
    if (not found or not _clean(found.group(1))) and (reference := _REFERENCE.search(text[:4000])) and _clean(reference.group(1)):
        found = reference
    if not found:
        # Some letters put the title right after the greeting instead of writing "Subject:".
        found = re.search(r"dear\s+(?:sir|madam)[^.]{0,20}?\s((?:disclosure|intimation) under.{20,200}?)(?=\s*(?:-{5}|pursuant|we )|$)", text[:4000], re.I)
    return found.group(1) if found else ""


def _title(text: str) -> str:
    titled = _TITLED.search(text)
    return _clean(re.sub(r"^(?:press|media) release titled\W*", "", titled.group(1), flags=re.I)) if titled else ""


def _clean(subject: str) -> str:
    """The subject without legal phrases, or nothing when that is all it said or it is really the address."""
    subject = _TRAILING.sub("", _LEAD_IN.sub("", plain(subject)))
    if _ADDRESS.search(subject) or _GENERIC.fullmatch(subject):
        return ""
    return subject if len(re.findall(r"[A-Za-z]", subject)) >= 12 and len(subject.split()) >= 2 else ""


def _from_body(body: str, topic: str) -> str:
    told = re.search(r"has (?:informed|submitted to) the exchange\s*(?:about|regarding|that)?\s*:?\s*(.*)", body, re.I)
    said = _LEAD_IN.sub("", plain(told.group(1) if told else body)).strip(" '\".-,")
    letters, known = (re.sub(r"[^a-z]", "", s.lower()) for s in (said, topic))
    return "" if len(letters) < 12 or letters in known or known in letters and len(letters) < len(known) + 12 else said


def _opening_sentence(text: str) -> str:
    told = _TOLD.search(plain(_opening(text)))
    sentence = _LEAD_IN.sub("", re.split(r"(?<=[a-z)]{2})\.\s|,?\s(?:as per|with) (?:the )?(?:following|below)", told.group(1))[0]) if told else ""
    return "" if len(sentence) < 12 or _ADDRESS.search(sentence) else sentence


def _penalty(fields: dict) -> float | None:
    try:
        return float(first(fields.get("AmountOfFineOrPenalty")) or 0) or None
    except ValueError:
        return None


def spoken_amount(text: str) -> float | None:
    found = _MONEY.search(text)
    number = found.group(1).replace(",", "") if found else ""
    return float(number) * _UNITS[found.group(2)[0].lower()] or None if re.fullmatch(r"\d+(?:\.\d+)?", number) else None


def _tidy(text: str) -> str:
    text = re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"\(\s*\)", " ", text))
    text = re.sub(r"\s+", " ", text).strip(" -–—|:,.;'\"“”")
    text = text[:1].upper() + text[1:]
    return text if len(text) <= 190 else text[:187].rsplit(" ", 1)[0] + "…"
