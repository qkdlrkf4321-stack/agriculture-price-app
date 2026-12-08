"""Read-only browser check of the official Garak OZ price report."""
import asyncio
import json
import re
from playwright.async_api import async_playwright

URL = "https://temp.garak.co.kr/price/OZViewer.do?R010680=10&R010690=30&R010700=10"

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = await browser.new_page(viewport={"width": 1440, "height": 1100}, device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)[:250]))
        response = await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(10000)

        initial_json = await page.evaluate("""() => JSON.stringify((() => {
          const form = document.querySelector('#aForm');
          const els = form ? Array.from(form.querySelectorAll('input,select,textarea')) : [];
          return {
            title: document.title,
            formAction: form?.action || null,
            elements: els.map(e => ({
              tag:e.tagName, id:e.id, name:e.name, type:e.type || '',
              value: e.value || '',
              options: e.tagName==='SELECT' ? Array.from(e.options).map(o=>({value:o.value,text:o.text.trim()})).slice(0,20) : undefined
            })).filter(e => !/EncodeData|survey|email|tel|auth/i.test((e.id||'')+' '+(e.name||''))),
            viewer: (() => {const x=document.querySelector('#OZViewer');return x?{tag:x.tagName,html:x.outerHTML.slice(0,800)}:null})(),
            bodyText:(document.body.innerText||'').slice(0,2500)
          };
        })())""")
        initial = json.loads(initial_json) if initial_json else None

        # Reproduce the official search form: same date and item as the user's screenshot.
        await page.evaluate("""() => {
          const set=(id,v)=>{const e=document.getElementById(id); if(e){e.value=v; e.dispatchEvent(new Event('change',{bubbles:true}));}};
          set('s_date','2026.12.08');
          set('e_date','2026.12.08');
          set('total_search_gubun','2');
          set('total_search_pummok','청양고추');
          const market=document.querySelector('#aForm input[name="market"]');
          if(market) market.value='garak';
        }""")
        before_url = page.url
        try:
            await page.evaluate("""() => {
              if (typeof fnSearch === 'function') fnSearch();
              else {
                const form=document.querySelector('#aForm');
                if(form) form.submit();
              }
            }""")
            await page.wait_for_load_state("domcontentloaded", timeout=30000)
        except Exception:
            pass
        await page.wait_for_timeout(20000)

        result_json = await page.evaluate("""() => JSON.stringify((() => {
          const viewer=document.querySelector('#OZViewer');
          const body=document.body.innerText||'';
          const textNodes=[];
          const walker=document.createTreeWalker(viewer||document.body,NodeFilter.SHOW_TEXT);
          let node,count=0;
          while((node=walker.nextNode())&&count<5000){
            const t=(node.nodeValue||'').trim();
            if(t){textNodes.push(t);count++;}
          }
          const canvases=Array.from(document.querySelectorAll('canvas')).map(c=>({w:c.width,h:c.height}));
          const svgs=Array.from(document.querySelectorAll('svg')).slice(0,10).map(s=>({text:(s.textContent||'').slice(0,500),html:s.outerHTML.slice(0,500)}));
          const matches=[];
          for(const term of ['청양고추','66,106','66106','55,708','55708']){
            const p=body.indexOf(term);
            matches.push({term,found:p>=0,context:p>=0?body.slice(Math.max(0,p-120),p+220):''});
          }
          return {
            title:document.title,
            url:location.href,
            formValues:Array.from(document.querySelectorAll('#aForm input,#aForm select')).map(e=>({id:e.id,name:e.name,value:e.value})).filter(e=>! /EncodeData|survey|email|tel|auth/i.test((e.id||'')+' '+(e.name||''))),
            bodyText:body.slice(-6000),
            matches,
            viewerTag:viewer?.tagName||null,
            viewerHtml:viewer?.outerHTML?.slice(0,3000)||'',
            viewerText:(viewer?.innerText||'').slice(0,3000),
            textNodes:textNodes.slice(0,300),
            canvases, svgs
          };
        })())""")
        result = json.loads(result_json) if result_json else None
        print(json.dumps({
            "http_status": response.status if response else None,
            "before_url": before_url,
            "initial": initial,
            "result": result,
            "page_errors": errors[:20],
        }, ensure_ascii=False))
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
