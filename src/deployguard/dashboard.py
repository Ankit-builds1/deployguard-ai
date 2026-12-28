"""Offline report. All deployment values are escaped text."""

from collections import Counter
from html import escape


def render(rows, now):
    counts = Counter(r["state"] for r in rows)
    options = "".join(f"<option>{escape(x)}</option>" for x in sorted(counts))
    cards = "".join(f"<article>{escape(x)}<b>{n}</b></article>" for x, n in counts.most_common())
    table = ""
    for row in rows:
        cells = "".join("<td>" + escape(str(v or "—")) + "</td>" for v in row.values())
        table += "<tr>" + cells + "</tr>"
    return f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy"
content=
"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>WakeQuill · Local audit</title>
<style>
body{{background:#0d1723;color:#e3edf8;font:15px system-ui;margin:5vw}}
h1{{letter-spacing:-1px}}small{{color:#84ddcb;letter-spacing:2px}}
section{{display:flex;flex-wrap:wrap;gap:12px;margin:32px 0}}
article,input,select{{background:#182839;padding:16px;color:#c2d4ec;
border:1px solid #344c63;border-radius:9px}}
article{{min-width:120px;font-size:12px}}b{{display:block;font-size:30px;color:#84ddcb}}
table{{width:100%;text-align:left;border-collapse:collapse}}
td,th{{padding:14px;border-bottom:1px solid #344c63}}div{{overflow:auto;margin-top:20px}}
tr:hover{{background:#182839}}th{{color:#94abc5}}
</style><small>WAKEQUILL / LOCAL REPORT</small><h1>Deployment health</h1>
<p>{len(rows)} endpoints · Snapshot taken {now.strftime("%d %b %Y · %H:%M UTC")}</p>
<section>{cards}</section>
<input id=q aria-label="Search" placeholder="Search projects or URLs">
<select id=filter aria-label="Filter by state"><option value="">All states</option>
{options}</select>
<div><table><thead><tr><th>Project<th>URL<th>State<th>Last result<th>HTTP
<th>App HTTP<th>Provider stage
<th>Checked UTC<th>Browser<th>Points<th>Coverage %
</tr></thead><tbody>{table}</tbody></table></div>
<script>
const search=document.querySelector('#q'), state=document.querySelector('#filter');
function update() {{
 for(const row of document.querySelectorAll('tbody tr')) {{
 row.hidden=(state.value && row.cells[2].textContent!==state.value) ||
 !row.textContent.toLowerCase().includes(search.value.toLowerCase());
 }}
}}
search.oninput=update;state.onchange=update;
</script></html>"""
