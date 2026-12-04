"""Compare published digest instants to publisher metadata, with a bounded request budget."""
from html.parser import HTMLParser
import json
from urllib.parse import urlsplit

PUBLISHERS = {
    "Público": {"www.publico.pt", "publico.pt"}, "Observador": {"observador.pt"},
    "Expresso": {"expresso.pt"}, "RTP Notícias": {"www.rtp.pt"}, "Económico": {"jornaleconomico.sapo.pt"},
    "Notícias ao Minuto": {"www.noticiasaominuto.com"}, "SIC Notícias": {"sicnoticias.pt"},
    "Eco": {"eco.sapo.pt"}, "CNN Portugal": {"cnnportugal.iol.pt"}, "DN": {"www.dn.pt", "dn.pt"},
    "CM": {"www.cmjornal.pt", "cmjornal.pt"}, "JN": {"www.jn.pt", "jn.pt"},
    "Negócios": {"www.jornaldenegocios.pt"}, "Renascença": {"rr.pt"}, "SOL": {"sol.iol.pt"},
}


class Publication(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = set()
        self.ld = None

    def handle_starttag(self, tag, attrs):
        obj = dict(attrs)
        if tag == "meta" and (obj.get("property") == "article:published_time" or obj.get("itemprop") == "datePublished"):
            if obj.get("content"):
                self.values.add(obj["content"])
        if tag == "script" and obj.get("type") == "application/ld+json":
            self.ld = []

    def handle_data(self, data):
        if self.ld is not None:
            self.ld.append(data)

    def handle_endtag(self, tag):
        if tag != "script" or self.ld is None:
            return
        try:
            def walk(value, depth=0):
                if depth > 8:
                    return
                if isinstance(value, dict):
                    if value.get("@type") in ("Article", "NewsArticle", "ReportageNewsArticle", "BlogPosting"):
                        published = value.get("datePublished")
                        if isinstance(published, str):
                            self.values.add(published)
                    if "@graph" in value:
                        walk(value["@graph"], depth + 1)
                elif isinstance(value, list):
                    for row in value:
                        walk(row, depth + 1)
            walk(json.loads("".join(self.ld)))
        except (ValueError, RecursionError):
            pass
        finally:
            self.ld = None


def compare(digest, now, read, parse):
    candidates = {}
    for group in digest:
        for article in group:
            url = urlsplit(article["url"])
            media = article["media"]
            if (url.scheme == "https" and url.netloc in PUBLISHERS.get(media, ())
                    and url.port is None and not url.username):
                candidates.setdefault(media, article)
    roster = list(PUBLISHERS)
    offset = now.date().toordinal() % len(roster)
    selected = (roster[offset:] + roster[:offset])[:3]
    rows = {}
    for media in selected:
        article = candidates.get(media)
        if article is None:
            rows[media] = "unavailable"
            continue
        try:
            raw = read(article["url"])
            parser = Publication()
            parser.feed(raw.decode("utf8", errors="replace"))
            source = set()
            for value in parser.values:
                try:
                    source.add(parse(value))
                except (ValueError, RuntimeError):
                    continue
            if len(source) != 1:
                rows[media] = "ambiguous_or_unavailable"
                continue
            delta = abs((parse(article["date_published"]) - source.pop()).total_seconds())
            rows[media] = ("match" if delta <= 120 else "one_hour_shift" if abs(delta - 3600) <= 120 else "timestamp_mismatch")
        except (ValueError, RuntimeError, OSError):
            rows[media] = "unavailable"
    issues = sorted({value for value in rows.values() if value in {"one_hour_shift", "timestamp_mismatch"}})
    return issues, None, {"publishers": rows}
