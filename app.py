from flask import Flask, render_template, request, jsonify, send_file
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.units import mm
from io import BytesIO
from datetime import datetime
from urllib.parse import urlparse, urljoin
import re, time, requests

app=Flask(__name__)
LAST={}

def normalize(raw):
    raw=(raw or "").strip()
    if not raw: raise ValueError("Enter a website URL.")
    if not re.match(r"^https?://",raw,re.I): raw="https://"+raw
    p=urlparse(raw)
    if p.scheme not in ("http","https") or not p.hostname: raise ValueError("Enter a valid public http/https URL.")
    return raw

def analyze_requirements(raw):
    lines=[x.strip(" •\t-") for x in (raw or "").splitlines() if x.strip(" •\t-")]
    if not lines: raise ValueError("Add at least one requirement, one per line.")
    if len(lines)>30: raise ValueError("Please keep the first version to 30 requirements or fewer.")
    result=[]
    for i,line in enumerate(lines,1):
        low=line.lower()
        if any(k in low for k in ("login","log in","sign in","password","authentication","checkout","payment","purchase","delete account")):
            kind="Manual review"; action="Review the protected or potentially destructive workflow with an authorized test account."; expected="The specified workflow behaves according to the requirement."; automated=False
        elif any(k in low for k in ("search","find product","filter")):
            kind="Search"; action="Check that a search input or search control exists on the page."; expected="A visible search control is available."; automated=True
        elif any(k in low for k in ("form","contact","register","registration","submit")):
            kind="Form"; action="Check that the page contains a form with at least one input field."; expected="A form and user input fields are present."; automated=True
        elif any(k in low for k in ("mobile","responsive","small screen","phone")):
            kind="Responsive"; action="Check the page at a 390px viewport for horizontal overflow."; expected="The document fits within the mobile viewport."; automated=True
        elif any(k in low for k in ("navigation","menu","link","page should open")):
            kind="Navigation"; action="Check that the page exposes at least one navigable link."; expected="At least one navigation link is present."; automated=True
        elif any(k in low for k in ("heading","title","content")):
            kind="Content"; action="Check that the page has a non-empty title and a primary heading."; expected="A document title and H1 heading are present."; automated=True
        else:
            kind="Manual review"; action="Review this requirement and define a specific observable acceptance check."; expected="The application satisfies the stated requirement."; automated=False
        result.append({"id":f"REQ-{i:03d}","text":line,"type":kind,"test_id":f"TC-REQ-{i:03d}","action":action,"expected":expected,"automated":automated,"approved":True})
    return result

def inspect_and_execute(raw, requirements=None):
    url=normalize(raw); started=datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    cases=[]; issues=[]; page_title=""; final_url=url; status=None; page_meta={}
    def add(name,group,expected,actual,passed,details=""):
        cases.append({"id":f"TC-{len(cases)+1:03d}","name":name,"group":group,"expected":expected,
                     "actual":actual,"status":"PASS" if passed else "FAIL","details":details})
        if not passed: issues.append({"id":cases[-1]["id"],"title":name,"severity":"High" if group=="Navigation" else "Medium","details":actual})
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(viewport={"width":1365,"height":768},ignore_https_errors=True)
        page=context.new_page()
        console=[]; page.on("pageerror",lambda e:console.append(str(e)[:250]))
        try:
            response=page.goto(url,wait_until="domcontentloaded",timeout=30000)
            status=response.status if response else None
            try: page.wait_for_load_state("load",timeout=10000)
            except PlaywrightTimeout: pass
            final_url=page.url; page_title=page.title() or "(missing)"
            page_meta=page.evaluate("""() => ({
              title:document.title, h1:[...document.querySelectorAll('h1')].map(x=>x.innerText.trim()),
              links:[...document.querySelectorAll('a[href]')].map(a=>({text:(a.innerText||a.getAttribute('aria-label')||'').trim(),href:a.href,target:a.target})).slice(0,35),
              buttons:[...document.querySelectorAll('button,[role=button],input[type=button],input[type=submit]')].map((b,i)=>({index:i,text:(b.innerText||b.value||b.getAttribute('aria-label')||'').trim(),disabled:b.disabled})).slice(0,20),
              forms:[...document.forms].map((f,i)=>({index:i,fields:[...f.querySelectorAll('input:not([type=hidden]),textarea,select')].map(x=>({type:x.type||x.tagName.toLowerCase(),name:x.name,required:x.required,placeholder:x.placeholder,label:x.labels?.[0]?.innerText||x.getAttribute('aria-label')||''}))})).slice(0,10),
              images:[...document.images].map(i=>({src:i.currentSrc||i.src,alt:i.getAttribute('alt'),loaded:i.complete&&i.naturalWidth>0})).slice(0,30),
              viewportWidth:innerWidth,docWidth:document.documentElement.scrollWidth,
              bodyText:(document.body?.innerText||'').slice(0,12000)
            })""")
            add("Target website responds","Navigation","HTTP status 200–399",f"HTTP {status}",bool(status and 200<=status<400),"Initial browser navigation.")
            add("Page has a document title","Content","Non-empty title",page_title,page_title not in ("","(missing)"),"Generated from inspected DOM.")
            add("Page contains a primary heading","Content","At least one H1",f"{len(page_meta.get('h1',[]))} H1 found",len(page_meta.get("h1",[]))>0,"Semantic content check.")
            # Generate link test cases from discovered anchors, then execute via HTTP GET.
            for link in page_meta.get("links",[])[:15]:
                href=link.get("href",""); label=link.get("text") or href
                if not href or href.startswith(("mailto:","tel:","javascript:")): continue
                if urlparse(href).scheme not in ("http","https"): continue
                try:
                    rr=requests.get(href,timeout=10,allow_redirects=True,headers={"User-Agent":"TestPilot Academic QA"})
                    good=rr.status_code<400
                    add(f"Link responds: {label[:55]}","Navigation","HTTP status below 400",f"HTTP {rr.status_code} · {href[:160]}",good,"Generated from an actual anchor found on the page.")
                except Exception as e:
                    add(f"Link responds: {label[:55]}","Navigation","Reachable link",str(e)[:200],False,"Request timed out or failed.")
            # Generate button tests and execute non-destructive visibility/enabled checks
            for b in page_meta.get("buttons",[])[:12]:
                idx=b["index"]; label=b["text"] or f"Button {idx+1}"
                try:
                    loc=page.locator("button,[role=button],input[type=button],input[type=submit]").nth(idx)
                    visible=loc.is_visible(); enabled=loc.is_enabled()
                    add(f"Button available: {label[:50]}","Interaction","Visible and enabled",f"visible={visible}, enabled={enabled}",visible and enabled,
                        "Interaction control was inspected; click actions are not triggered automatically to avoid destructive actions.")
                except Exception as e: add(f"Button available: {label[:50]}","Interaction","Visible and enabled",str(e)[:160],False)
            # Forms: generated field and required-validation tests, no actual submission
            for fi,form in enumerate(page_meta.get("forms",[])[:6]):
                fields=form.get("fields",[])
                add(f"Form {fi+1} contains fields","Forms","At least one user input",f"{len(fields)} field(s)",len(fields)>0,"Form structure generated from live DOM.")
                for fld in fields[:8]:
                    label=fld.get("label") or fld.get("name") or fld.get("placeholder") or fld.get("type","field")
                    if fld.get("required"):
                        try:
                            form_loc=page.locator("form").nth(fi)
                            # Test required validation without submitting data to server.
                            valid=form_loc.evaluate("(f)=>f.checkValidity()")
                            add(f"Required validation: {label[:45]}","Forms","Empty required form is invalid",f"form.checkValidity()={valid}",not valid,"Client-side HTML constraint validation; no form submission.")
                        except Exception as e: add(f"Required validation: {label[:45]}","Forms","Invalid when required field empty",str(e)[:150],False)
                    has_label=bool(fld.get("label") or fld.get("name") or fld.get("placeholder"))
                    add(f"Field has identifier: {label[:45]}","Forms","Label/name/placeholder exists", "Identifier present" if has_label else "No accessible identifier",has_label,"Generated from form field attributes.")
            # Responsive layout test
            desktop=page_meta.get("docWidth",0)<=page_meta.get("viewportWidth",0)
            add("Desktop layout has no horizontal overflow","Responsive","Document width <= viewport",f"document={page_meta.get('docWidth')}px, viewport={page_meta.get('viewportWidth')}px",desktop)
            page.set_viewport_size({"width":390,"height":844}); page.wait_for_timeout(250)
            mobile=page.evaluate("()=>({vw:innerWidth,dw:document.documentElement.scrollWidth})")
            add("Mobile layout has no horizontal overflow","Responsive","Document width <= 390px",f"document={mobile['dw']}px, viewport={mobile['vw']}px",mobile["dw"]<=mobile["vw"])
            # Images
            broken=[i for i in page_meta.get("images",[]) if not i.get("loaded")]
            add("Images load successfully","Assets","All sampled images loaded",f"{len(broken)} broken image(s)",len(broken)==0,"Image loading status from browser DOM.")
            no_alt=[i for i in page_meta.get("images",[]) if i.get("alt") is None]
            add("Images have alt attributes","Accessibility","Images include alt attribute",f"{len(no_alt)} missing alt attribute(s)",len(no_alt)==0,"Decorative images should use alt=\"\".")
            add("No uncaught page errors","Runtime","No uncaught JavaScript exceptions",f"{len(console)} page error(s)",len(console)==0,"Browser pageerror events collected.")
            for req in requirements or []:
                kind=req.get("type"); passed=None; actual="Manual review required"
                if kind=="Search":
                    found=page.locator('input[type="search"],input[placeholder*="search" i],[role="search"] input').count()>0
                    passed=found; actual="Search control found" if found else "No search control found"
                elif kind=="Form":
                    found=len(page_meta.get("forms",[]))>0 and any(f.get("fields") for f in page_meta.get("forms",[]))
                    passed=found; actual=f"{len(page_meta.get('forms',[]))} form(s) found"
                elif kind=="Navigation":
                    found=len(page_meta.get("links",[]))>0
                    passed=found; actual=f"{len(page_meta.get('links',[]))} link(s) found"
                elif kind=="Content":
                    found=bool(page_title and page_meta.get("h1"))
                    passed=found; actual=f"Title present={bool(page_title)}, H1 count={len(page_meta.get('h1',[]))}"
                elif kind=="Responsive":
                    found=mobile["dw"]<=mobile["vw"]
                    passed=found; actual=f"Document={mobile['dw']}px, viewport={mobile['vw']}px"
                case_status="PASS" if passed is True else "FAIL" if passed is False else "REVIEW"
                cases.append({"id":req.get("test_id","TC-REQ"),"requirement_id":req.get("id"),"name":req.get("text","Requirement check"),"group":"Requirement-based · "+str(kind),"expected":req.get("expected","Requirement is satisfied"),"actual":actual,"status":case_status,"details":req.get("action","")})
                if passed is False: issues.append({"id":req.get("test_id","TC-REQ"),"title":req.get("text","Requirement check"),"severity":"Medium","details":actual})
        except Exception as e:
            add("Browser navigation completes","Navigation","Website loads in Chromium",str(e)[:300],False,"Navigation could not complete.")
        finally: browser.close()
    passed=sum(x["status"]=="PASS" for x in cases); failed=sum(x["status"]=="FAIL" for x in cases)
    evaluated=passed+failed
    return {"project":"TestPilot — Automatic Website Testing & Automated QA","url":url,"final_url":final_url,"title":page_title,
      "generated_at":started,"http_status":status,"score":round(100*passed/evaluated) if evaluated else 0,
      "total":len(cases),"passed":passed,"failed":failed,"cases":cases,"issues":issues,
      "page_meta":page_meta,"notes":["Test cases are generated automatically from the live page DOM and then executed/validated; no requirements need to be entered.",
      "The checks are deterministic browser/DOM checks, not an AI language-model assessment of business requirements.",
      "Form submissions and button clicks are not triggered to avoid purchases, deletion, or other side effects.",
      "This prototype checks visible public pages; login, CAPTCHA and multi-step workflows need configured test scripts.",
      "Only test sites you own or are authorized to assess."]}

@app.route("/")
def home(): return render_template("index.html")
@app.route("/api/analyze",methods=["POST"])
def analyze():
    try:
        data=request.get_json(silent=True) or {}
        return jsonify({"requirements":analyze_requirements(data.get("requirements",""))})
    except Exception as e: return jsonify({"error":str(e)}),400

@app.route("/api/run",methods=["POST"])
def run():
    global LAST
    try:
        data=request.get_json(silent=True) or {}
        # URL-only workflow: discover test opportunities from the live page DOM.
        r=inspect_and_execute(data.get("url",""),requirements=None); LAST=r; return jsonify(r)
    except Exception as e: return jsonify({"error":str(e)}),400
@app.route("/report.pdf",methods=["POST"])
def pdf():
    r=request.get_json(silent=True) or LAST
    if not r or not r.get("cases"): return jsonify({"error":"Run tests first"}),400
    buf=BytesIO(); doc=SimpleDocTemplate(buf,pagesize=A4,leftMargin=15*mm,rightMargin=15*mm,topMargin=15*mm,bottomMargin=15*mm)
    st=getSampleStyleSheet(); st.add(ParagraphStyle(name="Tiny",parent=st["BodyText"],fontSize=7.5,leading=10))
    story=[Paragraph("TestPilot — Automatic Website Test Report",st["Title"]),Spacer(1,8),
      Paragraph(f"<b>Website:</b> {r['url']}<br/><b>Title:</b> {r.get('title','')}<br/><b>Run:</b> {r.get('generated_at','')}",st["BodyText"]),Spacer(1,10)]
    summary=[["TEST CASES","PASSED","FAILED","PASS RATE"],[str(r["total"]),str(r["passed"]),str(r["failed"]),f"{r['score']}%"]]
    t=Table(summary,colWidths=[40*mm]*4);t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#087F5B")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("ALIGN",(0,0),(-1,-1),"CENTER"),("GRID",(0,0),(-1,-1),.4,colors.grey),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]));story += [t,Spacer(1,12),Paragraph("Generated Test Cases & Execution Results",st["Heading2"])]
    rows=[["ID","Test case","Group","Expected","Actual","Status"]]
    for c in r["cases"]: rows.append([c["id"],Paragraph(c["name"],st["Tiny"]),c["group"],Paragraph(c["expected"],st["Tiny"]),Paragraph(c["actual"][:180],st["Tiny"]),c["status"]])
    tb=Table(rows,repeatRows=1,colWidths=[14*mm,42*mm,22*mm,39*mm,44*mm,16*mm])
    tb.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#087F5B")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.35,colors.HexColor("#DCE7E1")),("FONTSIZE",(0,0),(-1,-1),7),("VALIGN",(0,0),(-1,-1),"TOP"),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#F4F7F5")]),("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story += [tb,Spacer(1,12),Paragraph("Detected Defects",st["Heading2"])]
    if not r["issues"]: story.append(Paragraph("No failed checks detected in this run.",st["BodyText"]))
    for issue in r["issues"]: story.append(Paragraph(f"<b>{issue['id']} · {issue['title']} ({issue['severity']})</b><br/>{issue['details']}",st["Tiny"]));story.append(Spacer(1,4))
    story += [Spacer(1,10),Paragraph("Scope notes",st["Heading2"])]
    for n in r.get("notes",[]): story.append(Paragraph("• "+n,st["Tiny"]));story.append(Spacer(1,3))
    doc.build(story);buf.seek(0);return send_file(buf,mimetype="application/pdf",as_attachment=True,download_name="TestPilot_Test_Execution_Report.pdf")
if __name__=="__main__": app.run(host="127.0.0.1",port=5000,debug=False)
