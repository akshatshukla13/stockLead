import pytest

from stocklead import report
from stocklead.config import load_patterns
from stocklead.models import Item, utcnow
from stocklead.news_tags import NewsTagger, same_story_key
from stocklead.rules import Verdict
from stocklead.symbols import Security


def company(symbol, name):
    return Security(symbol, name, "EQ", f"ISIN{symbol}")


SECURITIES = [company(*pair) for pair in (
    ("ADANIENT", "Adani Enterprises Limited"), ("ADANIPOWER", "Adani Power Limited"), ("FORCEMOT", "Force Motors Limited"),
    ("DATAPATTNS", "Data Patterns (India) Limited"), ("CUB", "City Union Bank Limited"), ("AXISBANK", "Axis Bank Limited"),
    ("CSBBANK", "CSB Bank Limited"), ("MAHABANK", "Bank of Maharashtra"), ("YESBANK", "Yes Bank Limited"), ("NUVAMA", "Nuvama Wealth Management Limited"),
    ("AGIIL", "Agi Infra Limited"), ("SWANDEF", "Swan Defence and Heavy Industries Limited"), ("SBIN", "State Bank of India"),
    ("SBILIFE", "SBI Life Insurance Company Limited"), ("PAYTM", "One 97 Communications Limited"), ("PINELABS", "Pine Labs Limited"),
    ("BEL", "Bharat Electronics Limited"), ("QUICKHEAL", "Quick Heal Technologies Limited"), ("TECHM", "Tech Mahindra Limited"),
    ("CENTRALBK", "Central Bank of India"), ("MBEL", "M & B Engineering Limited"), ("M&M", "Mahindra & Mahindra Limited"),
    ("INFY", "Infosys Limited"), ("BSE", "BSE Limited"),
    ("TNPL", "Tamil Nadu Newsprint & Papers Limited"), ("PSB", "Punjab & Sind Bank"))]


@pytest.fixture
def tagger(config):
    return NewsTagger(config["news"]["tags"], SECURITIES, {s.symbol for s in SECURITIES} - {"AGIIL", "SWANDEF", "CSBBANK"})


def split(tagger, headline):
    tags = tagger.tag(headline)
    return ({v for k, v in tags if k in ("company", "group")}, {v for k, v in tags if k == "theme"}, {v for k, v in tags if k == "tone"})


# Real headlines from 24 Dec 2026.
@pytest.mark.parametrize("headline, names", [
    ("Adani Enterprises wins Rs 17,085 crore work order from UPEIDA for Ganga Expressway - scanx.trade", {"ADANIENT", "Adani"}),
    ("Now, CSB Bank Hit With A Cyberattack With Customer Accounts Compromised - Inc42", {"CSBBANK"}),
    ("Bank of Maharashtra cyberattack exposes risks beyond data theft: Policybazaar - Tech Observer Magazine", {"MAHABANK"}),
    ("Micro-cap jewellery stock cracks 42% in 3 days amid ED raid on AGI Infra; company denies association", {"AGIIL"}),
    ("Swan Defence bags ₹751-1,500 crore order from Norway’s Wilson ASA for four cargo vessels", {"SWANDEF"}),
    ("Paytm, Pine Labs fall up to 5% as Centre confirms UPI MDR rollout deferred", {"PAYTM", "PINELABS"}),
    ("BEL bags fresh orders worth ₹1,035 crore since December 10 disclosure", {"BEL"}),
    ("YES Bank shares surge 9.5% to over 2-month high", {"YESBANK"}),
    ("Infosys shares fall 2% amid broad IT sell-off", {"INFY"}),
    ("Punjab & Sind Bank reports attempted cyberattack with no financial loss", {"PSB"}),
    ("Tamil Nadu Newsprint shares rise on order", {"TNPL"}),
])
def test_companies_are_found(tagger, headline, names):
    assert split(tagger, headline)[0] == names


@pytest.mark.parametrize("headline", [
    "South Korea power company data breach exposes military documents linked to Air Force project",
    "Data breach at firm serving Ikea led to scams, over 16,000 customers affected",
    "Tax hurdles reduce many GIFT City outbound funds to mere pooling vehicles",
    "Axis Solutions touches roof on receiving order worth Rs 20 crore - Udaipur Kiran",
    "Diamond Power Infrastructure wins ₹16.61 lakh order from Echo Del Tech - scanx.trade",
    "ED raids spots linked to Tamil Nadu minister in money laundering probe",
    "Income Tax Department Conducts Searches In Delhi, Punjab And West Bengal",
    "Swiss central bank holds rates as Central Bank Governors meet",
    "Carlsberg India makes stellar IPO debut with 20% premium on the BSE - Udaipur Kiran",
])
def test_ordinary_words_are_not_companies(tagger, headline):
    assert split(tagger, headline)[0] == set()


def test_brokers_count_only_for_their_own_news(tagger):
    assert split(tagger, "Nuvama initiates Buy on Adani Power shares, sees 16% upside")[0] == {"ADANIPOWER", "Adani"}
    assert split(tagger, "Nuvama shares fall 4% after block deal")[0] == {"NUVAMA"}


def test_longer_short_name_wins(tagger):
    assert split(tagger, "SBI Life shares gain 3%")[0] == {"SBILIFE"}
    assert split(tagger, "SBI shares gain 3%")[0] == {"SBIN"}


def test_tones_separate_the_event_from_the_price_move(tagger):
    assert split(tagger, "CBI probe into Adani Power contract widens")[2] == {"bad_event"}
    assert split(tagger, "Adani Power shares crash 9%")[2] == {"after_fall"}
    assert split(tagger, "Cloudflare reports 3,000% surge in cyberattack response calls")[2] == {"bad_event"}


def test_themes(tagger):
    assert split(tagger, "Quick Heal, others to benefit as AI-cyberattacks rise")[1] == {"ai", "cybersecurity"}
    assert split(tagger, "Airlines said to maintain fares")[1] == set()


def test_same_story_from_two_publishers_is_one():
    assert same_story_key("BEL bags second order worth crores - Dailyhunt") == same_story_key("BEL bags second order worth crores - Mint")


@pytest.mark.parametrize("headline, events", [
    ("AGI Infra share price hits 20% lower circuit after ED raid - Business Upturn", {"raid"}),
    ("Income tax department conducts searches at Adani Power offices", {"raid"}),
    ("CBI raids multiple locations of firm accused of defrauding SBI of Rs 180 crores", set()),  # the bank is the victim
    ("ED raids Kolkata traders in ration case", set()),  # no listed company
    ("Paytm CEO resigns, shares fall", {"resignation"}),
    ("BEL bags fresh orders worth ₹1,035 crore since December 10 disclosure", {"order_win"}),
    ("Infosys shares fall 2% amid broad IT sell-off", set()),
])
def test_events_are_recognised_in_live_headlines(config, headline, events):
    tagger = NewsTagger(config["news"]["tags"], SECURITIES, {s.symbol for s in SECURITIES}, load_patterns()["patterns"])
    assert {v for k, v in tagger.tag(headline) if k == "event"} == events


def test_news_view_shows_the_past_record_of_an_event(config, db):
    patterns = load_patterns()["patterns"]
    tagger = NewsTagger(config["news"]["tags"], SECURITIES, {s.symbol for s in SECURITIES}, patterns)
    for number, title in enumerate(("ED raids Adani Power offices in Mumbai today", "Infosys shares fall 2% amid broad IT sell-off")):
        item = Item(source="mint", uid=str(number), kind="news", title=title, body="", link="", published_at=utcnow())
        item_id = db.add_item(item, Verdict("news", "news", False), None, utcnow(), True, None)
        db.add_tags(item_id, tagger.tag(title))
    text = report.news(db, None, "raid", False, False, patterns)
    assert "Adani Power" in text and "Infosys" not in text
    assert "Does not bounce back quickly" in text
    assert "Does not bounce back quickly" not in report.news(db, None, "INFY", False, False, patterns)


def test_every_event_type_has_a_label_and_a_past_record():
    for pattern in load_patterns()["patterns"]:
        assert pattern["history"] and len(pattern["label"]) <= 16 and pattern["side"] in ("dip", "pop")
