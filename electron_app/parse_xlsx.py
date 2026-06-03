#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv, json, re, sys, zipfile, xml.etree.ElementTree as ET
from pathlib import Path
IMAGE_EXTS={'.png','.jpg','.jpeg','.webp','.gif','.bmp','.tif','.tiff'}
ASPECT_MAP={'1':'1:1','2':'9:16','3':'16:9','4':'3:4','5':'4:3','6':'2:3','7':'3:2'}
ASPECT_VALUES={'auto','1:1','9:16','16:9','3:4','4:3','2:3','3:2'}
NS='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
NS_REL='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
NS_PKG='{http://schemas.openxmlformats.org/package/2006/relationships}'

def sanitize(name, fallback='image'):
    name=(name or '').strip()
    name=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',name)
    name=re.sub(r'\s+',' ',name).strip(' .')
    return (name or fallback)[:160]

def split_refs(v):
    if v is None: return []
    s=str(v).strip()
    return [x.strip() for x in re.split(r'[,，]\s*',s) if x.strip()] if s else []

def as_int(v, default=1):
    try:
        if v is None or v=='': return default
        return int(float(str(v).strip()))
    except Exception: return default

def normalize_aspect(v):
    if v is None: return 'auto'
    s=str(v).strip()
    if not s: return 'auto'
    if re.fullmatch(r'\d+(\.0+)?',s): s=str(int(float(s)))
    return ASPECT_MAP.get(s, s if s in ASPECT_VALUES else 'auto')

def col(ref):
    m=re.match(r'([A-Z]+)',ref.upper()); letters=m.group(1) if m else 'A'; n=0
    for ch in letters: n=n*26+ord(ch)-64
    return n

def shared(z):
    try: root=ET.fromstring(z.read('xl/sharedStrings.xml'))
    except KeyError: return []
    return [''.join(t.text or '' for t in si.iter(NS+'t')) for si in root.findall(NS+'si')]

def sheet_path(z):
    try:
        wb=ET.fromstring(z.read('xl/workbook.xml')); rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        sh=wb.find(NS+'sheets/'+NS+'sheet'); rid=sh.attrib.get(NS_REL+'id') if sh is not None else None
        if rid:
            for rel in rels.findall(NS_PKG+'Relationship'):
                if rel.attrib.get('Id')==rid:
                    target=rel.attrib.get('Target','worksheets/sheet1.xml').lstrip('/')
                    return target if target.startswith('xl/') else 'xl/'+target
    except Exception: pass
    return 'xl/worksheets/sheet1.xml'

def cell(c, sh):
    t=c.attrib.get('t')
    if t=='inlineStr': return ''.join(x.text or '' for x in c.iter(NS+'t'))
    v=c.find(NS+'v')
    if v is None or v.text is None: return ''
    raw=v.text
    if t=='s':
        try: return sh[int(raw)]
        except Exception: return raw
    try:
        if re.fullmatch(r'-?\d+',raw): return int(raw)
        if re.fullmatch(r'-?\d+\.\d+',raw): return float(raw)
    except Exception: pass
    return raw

def read_rows(path):
    p=Path(path)
    if p.suffix.lower()=='.csv':
        with p.open('r',encoding='utf-8-sig',newline='') as f: return [r for r in csv.reader(f)]
    with zipfile.ZipFile(p,'r') as z:
        sh=shared(z); root=ET.fromstring(z.read(sheet_path(z))); rows=[]
        for row in root.iter(NS+'row'):
            vals={}; mx=0
            for c in row.findall(NS+'c'):
                i=col(c.attrib.get('r','A1')); mx=max(mx,i); vals[i]=cell(c,sh)
            if mx: rows.append([vals.get(i,'') for i in range(1,mx+1)])
        return rows

class Matcher:
    def __init__(self, directory):
        self.directory=Path(directory).expanduser() if directory else None; self.by_name={}; self.by_stem={}
        if self.directory and self.directory.exists():
            for p in self.directory.rglob('*'):
                if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                    self.by_name[p.name.lower()]=p; self.by_stem.setdefault(p.stem.lower(),p)
    def find(self,name):
        p=Path(name).expanduser()
        if p.is_absolute() and p.exists(): return p
        if self.directory:
            q=self.directory/name
            if q.exists(): return q
        return self.by_name.get(Path(name).name.lower()) or self.by_stem.get(Path(name).stem.lower())

def parse(excel_path, image_dir):
    rows=read_rows(excel_path)
    if not rows: return []
    header=[str(x).strip() for x in rows[0]]
    has_model=len(header)>=3 and header[2] in {'模型','模型版本'}
    matcher=Matcher(image_dir); out=[]
    for row_no,row in enumerate(rows[2:],start=3):
        r=list(row)+['']*8; prompt=str(r[1] or '').strip()
        if has_model: refs=split_refs(r[3]); aspect=normalize_aspect(r[4]); repeat=max(1,as_int(r[5],1))
        else: refs=split_refs(r[2]); aspect=normalize_aspect(r[3]); repeat=max(1,as_int(r[4],1))
        if not prompt and not refs: continue
        ref_paths=[]; missing=[]
        for ref in refs:
            p=matcher.find(ref)
            if p: ref_paths.append(str(p))
            else: missing.append(ref)
        err=''
        if not prompt: err='提示词不能为空'
        elif missing: err='参考图未找到：'+', '.join(missing)
        out.append({'rowNo':row_no,'prompt':prompt,'referenceNames':refs,'refPaths':ref_paths,'aspect':aspect,'repeat':repeat,'status':'异常' if err else '待提交','error':err,'outputs':[],'taskIds':[],'nameStem':sanitize(Path(refs[0]).stem if refs else f'无参考图_{row_no}')})
    return out

if __name__=='__main__':
    try:
        print(json.dumps({'ok':True,'tasks':parse(sys.argv[1], sys.argv[2] if len(sys.argv)>2 else '')}, ensure_ascii=False))
    except Exception as e:
        import traceback
        print(json.dumps({'ok':False,'error':str(e),'trace':traceback.format_exc()}, ensure_ascii=False))
        sys.exit(1)
