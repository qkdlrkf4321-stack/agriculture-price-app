"""Inspect public Garak price report page for search submission and viewer parameters."""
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
        self.current_script = None
        self.frames = []
        self.forms = []
        self.inputs = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self.current_script = {"src": a.get("src"), "body": ""}
            self.scripts.append(self.current_script)
        elif tag in ("iframe", "frame"):
            self.frames.append(a.get("src"))
        elif tag == "form":
            self.forms.append({k:a.get(k) for k in ("id","name","action","method")})
        elif tag == "input":
            self.inputs.append({k:a.get(k) for k in ("id","name","type","value")})
    def handle_data(self, data):
        if self.current_script is not None:
            self.current_script["body"] += data
    def handle_endtag(self, tag):
        if tag == "script":
            self.current_script = None

def snippets_for(body, tokens):
    out = []
    for token in tokens:
        start = 0
        count = 0
        while count < 3:
            pos = body.lower().find(token.lower(), start)
            if pos < 0:
                break
            out.append({
                "token": token,
                "snippet": re.sub(r"\\s+", " ", body[max(0, pos-500):pos+1000])[:1400],
            })
            start = pos + len(token)
            count += 1
    return out

def main():
    response = requests.get(
        URL, params=PARAMS,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=(8, 25)
    )
    parser = PageParser()
    parser.feed(response.text)
    inline_scripts = [x for x in parser.scripts if not x["src"]]
    script_details = []
    for index, item in enumerate(inline_scripts):
        body = item["body"]
        if any(token.lower() in body.lower() for token in (
            "start_ozjs", "connection.servlet", "sendToActionScript",
            "param_r1", "total_search_pummok", "s_date", "btn_sch"
        )):
            script_details.append({
                "index": index,
                "length": len(body),
                "snippets": snippets_for(body, [
                    "start_ozjs", "connection.servlet", "connection.reportname",
                    "sendToActionScript", "param_r1", "param_r2", "param_r3",
                    "total_search_pummok", "s_date", "e_date", "btn_sch",
                    "aForm.submit", "aForm",
                ])
            })
    deep = []
    for index, item in enumerate(inline_scripts):
        body = item["body"]
        for token in ("function fnSearch()", "function SetOZParamters_OZViewer()", "function fnSearch"):
            pos = body.find(token)
            if pos >= 0:
                deep.append({
                    "script_index": index,
                    "token": token,
                    "code": re.sub(r"\\s+", " ", body[pos:pos+9000])[:9000],
                })
                break
    print(json.dumps({
        "status_code": response.status_code,
        "final_url": response.url,
        "content_type": response.headers.get("content-type"),
        "content_length": len(response.content),
        "title": re.search(r"<title[^>]*>(.*?)</title>", response.text, re.I|re.S).group(1).strip() if re.search(r"<title[^>]*>(.*?)</title>", response.text, re.I|re.S) else "",
        "forms": parser.forms[:30],
        "inputs": parser.inputs[:100],
        "frames": parser.frames[:20],
        "external_scripts": [x["src"] for x in parser.scripts if x["src"]][:40],
        "inline_script_details": script_details[:10],
        "deep_functions": deep[:5],
    }, ensure_ascii=False))

if __name__ == "__main__":
    main()
