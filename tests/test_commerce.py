import pytest

from pipeline.ingest import Article, rss
from pipeline.ingest.commerce import commerce_reason, drop_commerce


def art(outlet, url, title, categories=()):
    return Article(id=url, source="rss", outlet=outlet, url=url, title=title, abstract="",
                   published_at="2026-11-30T12:00:00+00:00", categories=list(categories))


# The two posts found while labeling cluster_pairs.csv (real URLs and headlines, 2026-11-30).
GUARDIAN_SHOPPING = art(
    "The Guardian",
    "https://www.theguardian.com/thefilter-us/2026/nov/26/black-friday-household-essentials-sales-deals",
    "The 28 best household essentials worth stocking up on this Cyber Monday")
FOX_PROMO = art(
    "Fox News",
    "https://www.foxnews.com/outkick-betting/best-cyber-monday-sportsbook-promo-codes-2000-up-for-grabs-for-new-users",
    "Best Cyber Monday Sportsbook Promo Codes: $2000+ Up for Grabs for New Users")


def test_guardian_shopping_post_dropped():
    assert commerce_reason(GUARDIAN_SHOPPING) == "url section /thefilter-us/"


def test_fox_promo_code_post_dropped():
    assert commerce_reason(FOX_PROMO) == "url section /outkick-betting/"


@pytest.mark.parametrize("a", [
    art("New York Post", "https://nypost.com/shopping/cyber-monday-tv-deals-sales-2026/", "Best TV deals"),
    art("NBC News", "https://www.nbcnews.com/select/shopping/best-ipad-deals-rcna1", "The best iPad deals"),
    art("Fox News", "https://www.foxnews.com/deals/kate-spade-cyber-monday-deal", "Kate Spade deals"),
], ids=["nypost-shopping", "nbc-select-shopping", "fox-deals"])
def test_commerce_url_sections_dropped(a):
    assert commerce_reason(a).startswith("url section")


def test_headline_phrases_dropped_even_without_commerce_url():
    a = art("X", "https://example.com/news/1", "BetMGM Bonus Code FOXNEWS offers $1500 first bet")
    b = art("X", "https://example.com/news/2", "Winter coats are 40% off today")
    assert commerce_reason(a) == "headline 'Bonus Code'"
    assert commerce_reason(b) == "headline '40% off'"


def test_commerce_category_dropped():
    a = art("X", "https://example.com/2026/11/30/a", "Our favorite gifts", ["News", "Shopping"])
    b = art("X", "https://example.com/2026/11/30/b", "Gift guide", ["partners/sponsored"])
    assert commerce_reason(a) == "category 'Shopping'"
    assert commerce_reason(b) == "category 'partners/sponsored'"


@pytest.mark.parametrize("a", [
    # Real news ABOUT shopping and deals must stay (all from our 2026-11-30 ingest).
    art("HuffPost", "https://www.huffpost.com/entry/us-black-friday-spending_n_6b0c",
        "U.S. Shoppers Spent Billions On Black Friday While Seeking Wide-Ranging Deals"),
    art("The Hill", "https://thehill.com/business/6249075-black-friday-cyber-monday-sales-up/",
        "Black Friday sales up despite affordability concerns"),
    art("Washington Times", "https://www.washingtontimes.com/news/2026/nov/30/experts-flag-cyber-monday-risks/",
        "Experts flag increased Cyber Monday risks following widespread tech outages"),
    art("Wall Street Journal", "https://www.wsj.com/world/middle-east/saudi-arabia-mining-deals-d58?mod=rss",
        "Saudi Arabia Announces $136 Billion in Energy, Industry and Mining Deals"),
    art("NewsNation", "https://www.newsnationnow.com/business/your-money/ai-shopping-assistants/",
        "AI shopping assistants promise savings. Are they worth the cost?"),
    # Fox tags ordinary sports news "outkick/betting"; that tag alone must not drop it.
    art("Fox News", "https://www.foxnews.com/outkick-sports/lsu-stops-talking-greg-sankey",
        "LSU stops talking with Greg Sankey ahead of Thursday expulsion vote",
        ["fox-news/outkick/betting", "fox-news/sports"]),
    art("NewsNation", "https://www.newsnationnow.com/business/stocks-fall-50-points/",
        "Stocks fall as Fed signals rates will stay higher"),
], ids=["huffpost-spending", "hill-sales", "watimes-risks", "wsj-mining-deals",
        "newsnation-ai-shopping", "fox-sports-betting-tag", "plain-business"])
def test_real_news_about_shopping_kept(a):
    assert commerce_reason(a) is None


def test_drop_commerce_splits_and_gives_reasons():
    news = art("The Hill", "https://thehill.com/business/1-black-friday-sales-up/", "Black Friday sales up")
    kept, dropped = drop_commerce([GUARDIAN_SHOPPING, news, FOX_PROMO])
    assert kept == [news]
    assert [a.outlet for a, _ in dropped] == ["The Guardian", "Fox News"]


def test_rss_parse_keeps_categories_for_filtering():
    feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
      <item><title>Gift guide</title><link>https://example.com/a</link>
      <pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate><category>Shopping</category></item>
    </channel></rss>"""
    [a] = rss.parse(feed, "X")
    assert a.categories == ["Shopping"]
    assert commerce_reason(a) == "category 'Shopping'"
