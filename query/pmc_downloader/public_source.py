"""Download matched public PMC objects without a browser session."""
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote, quote
import csv
import hashlib
import json
import re
import tempfile
import xml.etree.ElementTree as ET

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from .core import is_supplementary_material_heading, validate_download, safe_filename
from .ranges import validate_pdf
from .report import write_json, sha256_file

BASE = 'https://pmc-oa-opendata.s3.amazonaws.com/'
HREF = '{http://www.w3.org/1999/xlink}href'


def expected_files(root):
    found = []
    sections = []
    for sec in root.iter('sec'):
        title = sec.find('title')
        if title is None or not is_supplementary_material_heading(''.join(title.itertext())):
            continue
        sections.append(sec)
        for el in sec.iter():
            href = el.get(HREF)
            if href and el.tag in ('supplementary-material', 'media', 'ext-link') and not href.startswith('#'):
                if el.tag == 'ext-link' and not Path(urlsplit(href).path).suffix:
                    continue
                if href not in found:
                    found.append(href)
    return sections, found


def object_info(v, item):
    u = urlsplit(item)
    if u.scheme != 's3' or u.netloc != 'pmc-oa-opendata' or not u.path.startswith('/'+v+'/'):
        raise ValueError('unexpected_object_location')
    name = unquote(u.path[len(v)+2:]); digest = parse_qs(u.query).get('md5',[''])[0]
    if not name or '/' in name or name != safe_filename(name) or not re.fullmatch('[a-fA-F0-9]{32}',digest):
        raise ValueError('invalid_official_object')
    return name, BASE+v+'/'+quote(name,safe=''), digest.lower()


def get(r, url, **kwargs):
    resp = r.get(url, timeout=(10,45), **kwargs); resp.raise_for_status(); return resp


def fetch_file(s, url, path, md5):
    def validate(p):
        with p.open('rb') as f:
            digest = hashlib.md5()
            for block in iter(lambda: f.read(1024*1024), b''):
                digest.update(block)
            if digest.hexdigest() != md5:
                raise ValueError('checksum_mismatch')
        ok, why = validate_download(p,filename=path.name)
        if not ok: raise ValueError(why)
        if path.suffix.lower()=='.pdf': validate_pdf(p)
    if path.exists():
        validate(path); return
    temp = None
    try:
        with get(s,url,stream=True) as resp, tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            temp=Path(f.name)
            for block in resp.iter_content(1024*1024): f.write(block)
        validate(temp); temp.rename(path)
    finally:
        if temp: temp.unlink(missing_ok=True)


def run_public(articles, output):
    output=Path(output).resolve(); output.mkdir(parents=True,exist_ok=True)
    fields='pmid pmcid article_url version article_status attachment_ref object_url file_status path bytes sha256 detail'.split()
    states=Counter(); count=0; total=0
    with requests.Session() as s, (output/'public_manifest.csv').open('w',newline='',encoding='utf-8-sig') as file:
        s.mount('https://',HTTPAdapter(max_retries=Retry(total=2,backoff_factor=.6,status_forcelist=(502,503,504))))
        writer=csv.DictWriter(file,fieldnames=fields); writer.writeheader()
        for a in articles:
            base=dict(pmid=a.pmid,pmcid=a.pmcid,article_url=a.url,version=''); rows=[]; state='article_error'; detail=''
            try:
                listing=ET.fromstring(get(s,BASE,params={'list-type':2,'prefix':a.pmcid+'.','delimiter':'/'}).content)
                if listing.findtext('{*}IsTruncated')!='false': raise ValueError('incomplete_object_listing')
                versions=[int(x.text.split('.')[1][:-1]) for x in listing.findall('{*}CommonPrefixes/{*}Prefix') if re.fullmatch(a.pmcid+r'\.\d+/',x.text or '')]
                if not versions: state='article_not_in_public_bucket'
                else:
                    v=f'{a.pmcid}.{max(versions)}'; base['version']=v
                    meta=get(s,BASE+v+'/'+v+'.json').json()
                    if meta['pmcid']!=a.pmcid or str(meta['version'])!=str(max(versions)) or (a.pmid and str(meta.get('pmid'))!=a.pmid): raise ValueError('article_identity_mismatch')
                    _,url,digest=object_info(v,meta['xml_url']); data=get(s,url).content
                    if hashlib.md5(data).hexdigest()!=digest: raise ValueError('xml_checksum_mismatch')
                    root=ET.fromstring(data); sections, refs=expected_files(root)
                    available={name:(url,md5) for name,url,md5 in (object_info(v,x) for x in meta.get('media_urls',[]))}
                    state='no_matching_xml_section' if not sections else 'no_matching_links'
                    folder=output/a.pmcid; folder.mkdir(exist_ok=True)
                    write_json(folder/'public_inventory.json',dict(version=v,xml_url=BASE+v+'/'+v+'.xml',refs=refs,matched_sections=len(sections)))
                    for ref in refs:
                        row=dict(attachment_ref=ref,file_status='not_distributed'); rows.append(row)
                        if ref not in available: continue
                        url,md5=available[ref]; path=folder/ref; row['object_url']=url
                        try:
                            fetch_file(s,url,path,md5); row.update(file_status='verified',path=str(path.relative_to(output)),bytes=path.stat().st_size,sha256=sha256_file(path)); count+=1; total+=row['bytes']
                        except Exception as exc: row.update(file_status='file_error',detail=str(exc))
                    if rows:
                        n=sum(x['file_status']=='verified' for x in rows)
                        state='complete' if n==len(rows) else 'partial' if n else 'files_unavailable'
            except Exception as exc: detail=str(exc)
            for row in rows or [{}]: writer.writerow({**base,'article_status':state,'detail':detail,**row})
            file.flush(); states[state]+=1; print(f'{a.pmcid}: {state} ({len(rows)} refs)',flush=True)
    ok=not any(states[x] for x in ('article_error','article_not_in_public_bucket','files_unavailable','partial'))
    result=dict(ok=ok,exit_code=0 if ok else 1,articles=len(articles),article_statuses=dict(states),verified=count,bytes=total,manifest=str(output/'public_manifest.csv'))
    write_json(output/'public_summary.json',result); return result
