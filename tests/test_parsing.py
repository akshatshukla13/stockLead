from datetime import datetime

import pytest

from conftest import FIXTURES
from stocklead.documents import order_amount, xbrl_fields
from stocklead.models import IST
from stocklead.rules import TopicRules
from stocklead.sources.nse import NseAnnouncements, clean_link
from stocklead.sources.rss_news import RssNews
from stocklead.symbols import Security, SymbolBook, company_key, parse_master


def ist(*parts):
    return datetime(*parts, tzinfo=IST)


def test_nse_feed_reads_every_item(config, feed):
    items = NseAnnouncements(config["nse"]).parse(feed)
    assert len(items) == 28
    aptech = next(i for i in items if "APTECHT_" in i.link)
    assert aptech.company == "Aptech Limited"
    assert aptech.topic == "Bagging/Receiving of orders/contracts"
    assert aptech.published_at == ist(2026, 12, 24, 13, 16, 31)


def test_same_filing_on_in_and_com_is_one_item(config, feed):
    nse = NseAnnouncements(config["nse"])
    other = feed.replace(b"nsearchives.nseindia.in/", b"nsearchives.nseindia.com/")
    assert other != feed
    assert {i.uid for i in nse.parse(feed)} == {i.uid for i in nse.parse(other)}


def test_link_without_folder_is_repaired():
    broken = "https://nsearchives.nseindia.inSMCGLOBAL_24122026125945_sebi_adj_order_DSC.PDF"
    good = "https://nsearchives.nseindia.in/corporate/SMCGLOBAL_24122026125945_sebi_adj_order_DSC.PDF"
    assert clean_link(broken) == good
    assert clean_link(good) == good
    assert clean_link("") == ""


def test_polls_faster_in_market_hours_and_near_midnight(config):
    nse = NseAnnouncements(config["nse"])
    assert nse.interval(ist(2026, 12, 24, 11, 0)) == 60
    assert nse.interval(ist(2026, 12, 24, 20, 0)) == 300
    assert nse.interval(ist(2026, 12, 26, 11, 0)) == 300  # Saturday
    assert nse.interval(ist(2026, 12, 26, 23, 50)) == 60


def test_news_feed_uses_utc_and_strips_markup():
    xml = (b'<?xml version="1.0"?><rss version="2.0"><channel><item><title><![CDATA[A &amp; B <b>wins</b> order]]></title>'
           b"<link>https://example.com/1</link><pubDate>Thu, 24 Dec 2026 17:38:54 +0530</pubDate></item></channel></rss>")
    (item,) = RssNews("test", "https://example.com", 60).parse(xml)
    assert item.title == "A & B wins order"
    assert item.published_at == ist(2026, 12, 24, 17, 38, 54)


def test_news_source_rejects_an_error_page():
    with pytest.raises(ValueError):
        RssNews("test", "https://example.com", 60).parse(b"<html><body>Access Denied</body>")


@pytest.mark.parametrize("topic, tier, group", [
    ("Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)", "material", "order_win"),
    ("Awarding of order(s)/contract(s)-(Sub-para 4-Para B)", "routine", "routine"),
    ("Actions initiated/taken or orders passed-XBRL", "risk", "negative"),
    ("Declaration of NAV", "routine", "routine"),
    ("Clarification - Financial Results", "routine", "routine"),
    ("Outcome of Board Meeting", "material", "results"),
    ("Board Meeting Intimation", "routine", "routine"),
    ("Disclosure under SEBI Takeover Regulations", "material", "takeover"),
    ("Update-Acquisition (including agreement to acquire)-XBRL", "material", "acquisition"),
    ("Agreements,Contracts,Arrangements,MOU-XBRL", "material", "agreement"),
    ("Public Announcement - Buyback of Shares", "material", "capital"),
    ("Capacity addition (Sub-para 3-Para B)", "material", "business"),
    ("Updates", "review", "unclassified"),
    ("A heading NSE has never used before", "review", "unclassified"),
    ("", "review", "unclassified"),
])
def test_topic_rules(config, topic, tier, group):
    verdict = TopicRules(config["topics"]).classify(topic)
    assert (verdict.tier, verdict.group) == (tier, group)


def test_xbrl_order_win():
    fields = xbrl_fields((FIXTURES / "xbrl_order_win.xml").read_bytes())
    assert fields["NSESymbol"] == "BONDADA"
    assert fields["ISIN"] == "INE0Q8P01029"
    assert order_amount(fields) == pytest.approx(56009949687.01)


def test_zero_amount_means_unknown_not_zero():
    assert order_amount(xbrl_fields((FIXTURES / "xbrl_zero_amount.xml").read_bytes())) is None


def test_several_orders_are_added_up():
    assert order_amount({"AmountOfTheOrdersOrContracts": ["100", "250.5"]}) == 350.5


APTECH = Security("APTECHT", "Aptech Limited", "EQ", "INE266F01018")
MAYUR = Security("MAYURUNIQ", "Mayur Uniquoters Ltd", "EQ", "INE040D01038")


def test_company_names_match_despite_spelling():
    assert company_key("DCG Cables & Wires Limited") == company_key("DCG CABLES AND WIRES LTD.")
    book = SymbolBook([APTECH, MAYUR])
    assert book.match("MAYUR UNIQUOTERS LIMITED").security is MAYUR
    assert book.match("Unknown Name Ltd", "https://x/APTECHT_24122026131553_a.pdf").method == "filename"


def test_unsure_matches_are_left_blank():
    twin = Security("APTECH2", "Aptech Ltd", "SM", "INE000000001")
    assert SymbolBook([APTECH, twin]).match("Aptech Limited") is None  # two companies, same name
    book = SymbolBook([APTECH, MAYUR])
    assert book.match("Aptech Limited", "https://x/MAYURUNIQ_24122026131553_a.pdf") is None  # name and file disagree
    assert book.match("DSP Mutual Fund - DSP Silver ETF") is None


def test_name_learned_from_xbrl_is_reused():
    book = SymbolBook([APTECH])
    assert book.match("Aptech Learning Limited") is None
    book.learn("Aptech Learning Limited", APTECH.isin)
    assert book.match("Aptech Learning Limited").method == "alias"


def test_both_nse_symbol_lists_are_read():
    main = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\nAPTECHT,Aptech Limited,EQ,x,10,1,INE266F01018,10\n"
    sme = "SYMBOL,NAME_OF_COMPANY,SERIES,DATE_OF_LISTING,PAID_UP_VALUE,ISIN_NUMBER,FACE_VALUE,\nADD,Alps Digital Devices Limited,ST,22-Dec-26,10,INE1XFU01025,10,\n"
    assert parse_master(main) == [APTECH]
    assert parse_master(sme)[0].isin == "INE1XFU01025"
