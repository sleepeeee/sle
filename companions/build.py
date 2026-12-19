#!/usr/bin/env python3
"""Generate portable ChatGPT/Codex, Claude, and single-skill Gemini ZIPs from source/."""
from pathlib import Path, PurePosixPath
import json,re,shutil,zipfile,hashlib,tempfile
try:
 import yaml
except ImportError:
 raise SystemExit('Install PyYAML for the source validation step: python -m pip install pyyaml')
BASE=Path(__file__).resolve().parent; SRC=BASE/'source'
PACKAGES=('prompt-architect','productivity-toolkit','sle-council-reviewer')
COPY_SHARED={
 'prompt-architect':{
  'prompt-architect':['history-policy.md','scientific-hypothesis-lifecycle-v1.md'],
  'sle-goal-designer':['history-policy.md','scientific-hypothesis-lifecycle-v1.md','research-methodology.md']},
 'productivity-toolkit':{'grilling':['history-policy.md','scientific-hypothesis-lifecycle-v1.md']},
 'sle-council-reviewer':{}}
MANUAL={'grill-me','handoff','teach','to-questionnaire','wait-what'}
LINK=re.compile(r'\[([^\]\n]+)\]\(([^)\s]+)\)')
PRIVATE_PATTERNS={
 'private Google Docs ID':r'docs\.google\.com/document/d/[A-Za-z0-9_-]{12,}',
 'absolute local path':r'(?i)\b[A-Z]:[\\/](?:Users|sle|aeroscholar|碩班)',
 'personal email':r'(?i)\b[A-Za-z0-9._%+-]+@(?:gmail\.com|outlook\.com|hotmail\.com|yahoo\.com)\b',
 'research-line name':r'(?i)sic-plm|etch\s*pit|plm-charter|etchpit',
 'credential':r'(?i)(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})',
}

def write(path,text):
 path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding='utf-8')
def jsonwrite(path,data):write(path,json.dumps(data,ensure_ascii=False,indent=2)+'\n')
def files(root):return sorted(x for x in root.rglob('*') if x.is_file())
def front(s):
 a=re.match(r'^---\n(.*?)\n---\n',s,re.S); assert a,'missing skill frontmatter'
 return yaml.safe_load(a.group(1)),s[a.end():].strip()
def target(path,url,root):
 if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:',url) or url.startswith('#'):return None
 t=(path.parent/url.split('#',1)[0]).resolve()
 assert t.is_relative_to(root.resolve()),f'outside package: {path} -> {url}'
 assert t.is_file(),f'missing packaged reference: {path} -> {url}'
 return t

def validate_text(root):
 for p in files(root):
  if p.suffix not in ('.md','.json','.yaml','.yml') and p.name!='LICENSE':continue
  s=p.read_text(encoding='utf-8')
  for name,pat in PRIVATE_PATTERNS.items():
   assert not re.search(pat,s),f'{name}: {p}'
  if p.suffix=='.md':
   for m in LINK.finditer(s):target(p,m.group(2),root)
  if p.suffix=='.json':json.loads(s)
  if p.suffix in ('.yaml','.yml'):assert isinstance(yaml.safe_load(s),dict)
  if p.name=='SKILL.md':
   md,_=front(s);assert md['name']==p.parent.name or p.parent==root,(p,md)
   assert isinstance(md['description'],str) and md['description']

def zipdir(root,dest):
 with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
  for p in files(root):
   assert not p.is_symlink();z.write(p,p.relative_to(root).as_posix())
 with zipfile.ZipFile(dest) as z:
  assert z.testzip() is None
  assert all(not n.startswith('/') and '..' not in PurePosixPath(n).parts for n in z.namelist())
  assert len(z.namelist())==len(set(z.namelist()))
 return dest

def inline_skill(root, main):
 """Inline every contained Markdown link transitively, once per file; no sibling references in Gemini."""
 main=main.resolve(); visited={main}; queue=[]; labels={main:'主技能（本文件開頭）'}; seen_refs={}
 def label(p):
  rel=p.relative_to(root.resolve()); return '內嵌參考：'+(rel.parts[-2] if p.name=='SKILL.md' else p.stem)
 def transform(p,s):
  def sub(m):
   t=target(p,m.group(2),root)
   if t is None:return m.group(0)
   if t not in visited:
    visited.add(t)
    digest=hashlib.sha256(t.read_bytes()).hexdigest() if t.name!='SKILL.md' else None
    if digest is not None and digest in seen_refs:
     labels[t]=labels[seen_refs[digest]]
    else:
     if digest is not None:seen_refs[digest]=t
     queue.append(t);labels[t]=label(t)
   return f'{m.group(1)}（{labels[t]}）'
  return LINK.sub(sub,s)
 meta,body=front(main.read_text(encoding='utf-8'))
 body=transform(main,body)
 # Router names are part of the workflow, not clickable references. Make the routed workflows locally available in Gemini.
 if main.parent.name=='productivity-router':
  body+='\n\nGemini：以下已內嵌七個專家工作流，不依賴其他已安裝 Skill。仍遵守各自觸發規則；只在使用者明確要求或符合該技能允許的觸發條件時執行。只問推薦哪個技能時僅建議，不啟動。'
  for n in sorted(x.parent.name for x in (root/'skills').glob('*/SKILL.md') if x.parent.name!='productivity-router'):
   t=(root/'skills'/n/'SKILL.md').resolve()
   if t not in visited:visited.add(t);queue.append(t);labels[t]=label(t)
 # An internal inline reference is not a new independently executing skill. Retain root invocation as controlling scope.
 out=[body];i=0
 while i<len(queue):
  p=queue[i];i+=1;s=p.read_text(encoding='utf-8')
  if p.name=='SKILL.md':_,s=front(s)
  out.append('## '+labels[p]+'\n\n'+transform(p,s))
 return '---\nname: '+meta['name']+'\ndescription: '+json.dumps(meta['description'],ensure_ascii=False)+'\n---\n\n'+'\n\n---\n\n'.join(out)+'\n',len(queue)

def build(WORK: Path, OUT: Path) -> list[dict]:
 OUT.mkdir()
 results=[]
 for pkg in PACKAGES:
  root=WORK/pkg;shutil.copytree(SRC/pkg,root)
  for s,refs in COPY_SHARED[pkg].items():
   for ref in refs:
    p=root/'skills'/s/'references'/ref;p.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(SRC/'shared'/ref,p)
  manifest=json.loads((root/'plugin.json').read_text());v=manifest['version']
  if not re.fullmatch(r'\d+\.\d+\.\d+',v):raise ValueError(v)
  expected=set(x.parent.name for x in (SRC/pkg/'skills').glob('*/SKILL.md'))
  assert len(expected)=={'prompt-architect':4,'productivity-toolkit':8,'sle-council-reviewer':3}[pkg]
  for p in root.glob('skills/*/SKILL.md'):
   m,_=front(p.read_text());assert m['name']==p.parent.name
  # Agent Plugins portable manifest plus synchronized legacy Codex metadata.
  legacy={k:manifest[k] for k in ('name','version','description','author','keywords','license')}
  legacy.update({'skills':'./skills','interface':manifest['extensions']['com.openai']['interface']})
  jsonwrite(root/'.codex-plugin/plugin.json',legacy)
  validate_text(root)
  gpt=zipdir(root,OUT/f'{pkg}-{v}-chatgpt-codex.zip')
  results.append({'platform':'ChatGPT/Codex','file':gpt.name,'skills':len(expected),'files':len(files(root))})
  # Claude package has native manifest and preserves skill directory layout.
  claude=WORK/f'{pkg}-claude'
  shutil.copytree(root,claude,ignore=lambda d,_: ('plugin.json','.codex-plugin') if Path(d)==root
                  else ('agents',) if Path(d).parent==root/'skills' else ())
  jsonwrite(claude/'.claude-plugin/plugin.json',{k:manifest[k] for k in ('name','version','description','author','keywords','license')})
  # Claude's manual-only frontmatter; guard still present in skill body on other hosts.
  for p in claude.glob('skills/*/SKILL.md'):
   if p.parent.name in MANUAL:
    s=p.read_text(encoding='utf-8');s=s.replace('\n---\n','\ndisable-model-invocation: true\n---\n',1);write(p,s)
  validate_text(claude)
  cl=zipdir(claude,OUT/f'{pkg}-{v}-claude.zip')
  results.append({'platform':'Claude','file':cl.name,'skills':len(expected),'files':len(files(claude))})
  # Individual Gemini packages. One root SKILL.md each, self-contained, plain text only.
  for name in sorted(expected):
   single=WORK/'gemini'/name;single.mkdir(parents=True)
   s,count=inline_skill(root,root/'skills'/name/'SKILL.md')
   write(single/'SKILL.md',s)
   shutil.copy2(root/'LICENSE',single/'LICENSE.md')
   # attribution text is inlined wherever referenced; add a copy to packages with no explicit link for license clarity
   if (root/'ATTRIBUTION.md').exists():shutil.copy2(root/'ATTRIBUTION.md',single/'ATTRIBUTION.md')
   validate_text(single)
   assert 1<=len(front(s)[0]['description'])<=1024,('Gemini description 上限 1024',name)  # 官方文件：Gemini Enterprise／Apps Skills（2026-12-11 查）；單檔 SKILL.md 本體上限 500,000 字元
   assert len(s)<500000 and len(files(single))<=100
   for m in LINK.finditer(s): assert re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:',m.group(2)) or m.group(2).startswith('#'),m.group(0)
   # exactly one frontmatter, no archive nesting, no external skill file paths in link syntax
   z=zipdir(single,OUT/f'gemini-{name}-{v}.zip')
   with zipfile.ZipFile(z) as f:assert f.namelist().count('SKILL.md')==1 and all(x.endswith('.md') for x in f.namelist())
   results.append({'platform':'Gemini','file':z.name,'skills':1,'files':len(files(single)),'inlined_documents':count,'skill_bytes':len(s.encode())})
 # Generate inventory from actual archives, not expected filenames.
 rows=[]
 for r in results:
  p=OUT/r['file']; r['sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
  with zipfile.ZipFile(p) as z:r['members']=z.namelist()
  rows.append(r)
 jsonwrite(OUT/'MANIFEST.json',rows)
 report=['# 公開版分發清單','', '產物來自同一份 source/，三個外掛各有 GPT/Codex 與 Claude 一包；Gemini 每技能一包。','靜態驗證：JSON、YAML、技能名、相對引用、私人識別碼掃描、ZIP 內容與 CRC 均通過；未實際安裝、呼叫 Google Docs 或執行模型。','']
 for r in rows:
  report.extend([f"## {r['file']}",f"平台：{r['platform']}；技能數 {r['skills']}；檔案數 {r['files']}；SHA-256 `{r['sha256']}`",'',*['- `'+m+'`' for m in r['members']], ''])
 write(OUT/'FILE-LIST.md','\n'.join(report))
 return rows

def publish(batch: Path, dest: Path) -> None:
 if dest.resolve()!=dest:raise ValueError(f'拒絕寫入連結目錄 {dest}')
 dest.mkdir(exist_ok=True)
 inventory=dest/'MANIFEST.json'
 managed=set()
 if inventory.exists():
  for row in json.loads(inventory.read_bytes()):
   name=row['file']
   if not re.fullmatch(r'[\w.-]+-\d+\.\d+\.\d+(?:-chatgpt-codex|-claude)?\.zip',name):
    raise ValueError(name)
   p=dest/name
   if p.exists() and not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==row['sha256']:
    managed.add(p)
  managed.update((inventory,dest/'FILE-LIST.md'))
 incoming=sorted(batch.iterdir(),key=lambda p:p.name=='MANIFEST.json')
 for src in incoming:
  p=dest/src.name
  if p.is_symlink() or (p.exists() and (p not in managed or not p.is_file())):
   raise FileExistsError(p)
 backup=batch.parent/'previous'
 backup.mkdir()
 moved=[]
 try:
  for p in managed:
   if p.exists():moved.append((p.rename(backup/p.name),p))
  for p in incoming:moved.append((p.rename(dest/p.name),p))
 except BaseException:
  for current,original in reversed(moved):current.rename(original)
  raise

if __name__=='__main__':
 if not __debug__:raise SystemExit('建包驗證需要啟用 assert')
 temp=Path(tempfile.gettempdir())
 if temp.stat().st_dev!=BASE.stat().st_dev:raise SystemExit('請將 TMPDIR 設為和 companions 同磁碟的暫存區')
 work=Path(tempfile.mkdtemp(prefix='companions-',dir=temp))
 rows=build(work,work/'exports')
 if len(rows)!=21 or len({r['file'] for r in rows})!=21:raise ValueError('應有 21 個不同的 ZIP')
 publish(work/'exports',BASE/'exports')
 print('PASS:',len(rows),'archives;',sum(r['skills'] for r in rows),'packaged skill instances; no private identifiers or missing relative Markdown links')
 for r in rows: print(r['file'],r['files'],r.get('inlined_documents',''),r.get('skill_bytes',''))
