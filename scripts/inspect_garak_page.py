"""Inspect the public Garak official price page for report endpoints."""
from html.parser import HTMLParser
import json
import re
import requests

URL = "https://temp.garak.co.kr/price/OZViewer.do"
PARAMS = {"R010680": "10", "R010690": "30", "R010700": "10"}

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.frames = []
        self.forms = []
        self.inputs = []
        self.links = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self.scripts.append(a.get("src") or "[inline]")
        elif tag in ("iframe", "frame"):
            self.frames.append(a.get("src"))
        elif tag == "form":
            self.forms.append({k:a.get(k) for k in ("id","name","action","method")})
        elif tag == "input":
            self.inputs.append({k:a.get(k) for k in ("id","name","type","value")})
        elif tag == "a":
            href = a.get("href")
            if href and (".do" in href or ".jsp" in href or "OZViewer" in href):
                self.links.append(href)

def main():
    headers = {"User-Agent": "Mozilla/5.0 (compatible; price-source-check/1.0)"}
    response = requests.get(URL, params=PARAMS, headers=headers, timeout=(8, 25))
    parser = PageParser()
    parser.feed(response.text)
    text = response.text
    # Return snippets around likely backend/report tokens without dumping cookies or response headers.
    tokens = ("OZViewer", "ozr", "report", ".do", "INVEST_DT", "R010680", "dataSource", "viewer")
    snippets = []
    for token in tokens:
        pos = text.lower().find(token.lower())
        if pos >= 0:
            snippets.append({"token": token, "snippet": re.sub(r"\\s+", " ", text[max(0,pos-180):pos+360])[:600]})
    print(json.dumps({
        "status_code": response.status_code,
        "final_url": response.url,
        "content_type": response.headers.get("content-type"),
        "content_length": len(response.content),
        "title": re.search(r"<title[^>]*>(.*?)</title>", text, re.I|re.S).group(1).strip() if re.search(r"<title[^>]*>(.*?)</title>", text, re.I|re.S) else "",
        "scripts": parser.scripts[:80],
        "frames": parser.frames[:30],
        "forms": parser.forms[:30],
        "inputs": parser.inputs[:100],
        "report_links": parser.links[:80],
        "snippets": snippets,
        "has_target_price_text": any(t in text for t in ("66,106", "66106", "청양고추")),
    }, ensure_ascii=False))

if __name__ == "__main__":
    main()
