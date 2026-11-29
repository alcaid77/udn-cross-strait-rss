
import requests
import re
import json
import html
import time
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urljoin

BASE_URL = "https://udn.com"
CATEGORY_URL = "https://udn.com/news/cate/6640"
FEED_URL = "https://udn.com/news/cate/6640"
OUTPUT_FILE = "feed.xml"
MAX_ITEMS = 60

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
}


def clean_text(value):
    if not value:
        return ""
    value = html.unescape(str(value))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def get_page(url):
    response = requests.get(
        url, headers=HEADERS, timeout=25
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def get_meta_description(soup):
    """优先取得新闻网页自身提供的摘要。"""

    for selector in [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]',
    ]:
        tag = soup.select_one(selector)
        if tag and tag.get("content"):
            value = clean_text(tag["content"])
            if len(value) >= 25:
                return value

    # 检查新闻网页的 JSON-LD 摘要
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text())
            objects = data if isinstance(data, list) else [data]

            for obj in objects:
                if not isinstance(obj, dict):
                    continue
                description = obj.get("description")
                if description:
                    value = clean_text(description)
                    if len(value) >= 25:
                        return value
        except Exception:
            continue

    return ""


def get_article_body(soup):
    selectors = [
        ".article-content__editor",
        ".article-content",
        "article",
        '[itemprop="articleBody"]',
    ]

    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            for bad in node.select(
                "script, style, iframe, .ad, .advertisement"
            ):
                bad.decompose()

            paragraphs = [
                clean_text(p.get_text(" ", strip=True))
                for p in node.select("p")
            ]
            paragraphs = [
                p for p in paragraphs if len(p) >= 20
            ]

            if paragraphs:
                return paragraphs

            text = clean_text(node.get_text(" ", strip=True))
            if len(text) >= 100:
                return [text]

    return []


def split_sentences(text):
    text = clean_text(text)
    parts = re.split(r"(?<=[。！？!?；;])\s*", text)
    return [
        p.strip() for p in parts
        if len(p.strip()) >= 12
    ]


def make_summary(paragraphs):
    """
    网页没有现成摘要时，综合正文前、中、后部分，
    选取多句内容，避免只截取第一句话。
    """

    if not paragraphs:
        return "本文暂无可用的详细摘要。"

    text = " ".join(paragraphs)
    sentences = split_sentences(text)

    if not sentences:
        return text[:220]

    if len(sentences) <= 2:
        return " ".join(sentences)[:260]

    # 分别从正文前段、中段、后段取代表性句子
    positions = [
        0,
        len(sentences) // 2,
        len(sentences) - 1,
    ]

    selected = []
    for pos in positions:
        sentence = sentences[pos]
        if sentence not in selected:
            selected.append(sentence)

    summary = " ".join(selected)

    if len(summary) > 280:
        summary = summary[:277].rstrip() + "..."

    return summary


def get_card_summary(link):
    """取得栏目列表卡片中网站已经提供的摘要。"""

    for parent in link.parents:
        if parent.name not in ["div", "article", "li"]:
            continue

        text = clean_text(parent.get_text(" ", strip=True))

        # 找到含有标题和新闻简介的较小新闻卡片
        if 60 <= len(text) <= 1800:
            paragraphs = [
                clean_text(p.get_text(" ", strip=True))
                for p in parent.select("p")
            ]
            for p in paragraphs:
                if len(p) >= 30:
                    return p

    return ""


def get_article_time(soup):
    for selector in [
        'meta[property="article:published_time"]',
        'meta[name="pubdate"]',
        'meta[itemprop="datePublished"]',
    ]:
        tag = soup.select_one(selector)
        if tag and tag.get("content"):
            return tag["content"]

    tag = soup.select_one("time")
    if tag:
        return tag.get("datetime") or tag.get_text(strip=True)

    return datetime.now(timezone.utc).isoformat()


def parse_date(value):
    try:
        value = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def get_news_links(soup):
    results = []
    seen = set()

    for link in soup.select('a[href*="/news/story/"]'):
        href = link.get("href", "").strip()
        title = clean_text(link.get_text(" ", strip=True))

        if not href or not title or len(title) < 5:
            continue

        url = urljoin(BASE_URL, href.split("?")[0])

        if url in seen:
            continue

        seen.add(url)

        results.append({
            "title": title,
            "url": url,
            "card_summary": get_card_summary(link),
        })

    return results


def process_article(item):
    print("处理新闻：", item["title"])

    try:
        soup = get_page(item["url"])

        # 以网页自身摘要为最高优先级
        summary = get_meta_description(soup)

        # 网页没有摘要时，再使用栏目列表中的现成简介
        if not summary and item["card_summary"]:
            summary = item["card_summary"]

        # 两者均不存在，才从全文生成概括
        if not summary:
            paragraphs = get_article_body(soup)
            summary = make_summary(paragraphs)

        date_value = get_article_time(soup)

        return {
            "title": item["title"],
            "url": item["url"],
            "summary": clean_text(summary),
            "published": parse_date(date_value),
        }

    except Exception as e:
        print("新闻处理失败：", e)

        # 保留栏目页面已经提供的摘要
        return {
            "title": item["title"],
            "url": item["url"],
            "summary": item["card_summary"] or
                       "请打开原文查看详细内容。",
            "published": datetime.now(timezone.utc),
        }


def create_rss(items):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = "联合新闻网 - 两岸"
    ET.SubElement(channel, "link").text = CATEGORY_URL
    ET.SubElement(channel, "description").text = (
        "联合新闻网两岸新闻 RSS，优先使用网页原有摘要，"
        "无摘要时再综合正文生成内容简介。"
    )
    ET.SubElement(channel, "language").text = "zh-TW"
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(
        datetime.now(timezone.utc)
    )

    for article in items:
        entry = ET.SubElement(channel, "item")

        ET.SubElement(entry, "title").text = article["title"]
        ET.SubElement(entry, "link").text = article["url"]
        ET.SubElement(entry, "guid", isPermaLink="true").text = (
            article["url"]
        )
        ET.SubElement(entry, "description").text = (
            article["summary"]
        )
        ET.SubElement(entry, "pubDate").text = format_datetime(
            article["published"]
        )

    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")

    tree.write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True
    )


def main():
    print("开始读取联合新闻网两岸栏目...")

    soup = get_page(CATEGORY_URL)
    links = get_news_links(soup)

    print("栏目中找到新闻：", len(links))

    if not links:
        raise RuntimeError(
            "没有找到新闻链接，请检查栏目网页结构，"
            "避免生成空 RSS。"
        )

    articles = []

    for index, item in enumerate(links[:MAX_ITEMS], 1):
        print(f"[{index}/{min(len(links), MAX_ITEMS)}]")
        article = process_article(item)
        articles.append(article)
        time.sleep(0.4)

    # 按发布时间由新到旧排列
    articles.sort(
        key=lambda x: x["published"],
        reverse=True
    )

    create_rss(articles)

    print("--------------------------------")
    print("RSS 生成成功！")
    print("新闻数量：", len(articles))
    print("输出文件：", OUTPUT_FILE)


if __name__ == "__main__":
    main()
