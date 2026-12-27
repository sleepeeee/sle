#!/usr/bin/env python3
"""Generate portable ChatGPT/Codex, Claude, and single-skill Gemini ZIPs.

提示詞架構師的技能直接取自 ../skills，其他外掛取自 source/。
python build.py        產生公開包到 exports/，私人內容一出現就停
python build.py --web  產生自己帳號用的網頁包，私人檔照 ~/.sle/web-pack.json 加進去，只寫到倉庫外
"""
from pathlib import Path, PurePosixPath
import json,os,re,shutil,sys,zipfile,hashlib,tempfile
try:
 import yaml
except ImportError:
 raise SystemExit('Install PyYAML for the source validation step: python -m pip install pyyaml')
BASE=Path(__file__).resolve().parent; SRC=BASE/'source'; SLE=BASE.parent
sys.path.insert(0,str(SLE/'scripts'))
from seats_web import PRIVATE      # 帳號、信箱、內網和金鑰的樣式只有那一份，外送審查材料時也用它
PACKAGES=('prompt-architect','productivity-toolkit','sle-council-reviewer')
# 正本 → 包內位置。沒列在這裡的連結目標只在電腦上的 SLE 有，包內只留文字
P='skills/prompt/references/'; R='skills/research-run/references/'
FROM_SLE={
 'prompt-architect':{
  'skills/prompt/SKILL.md':'skills/prompt/SKILL.md',
  **{P+n:P+n for n in ('design-method.md','design-cases.md','history.md','teamwork.md')},
  R+'qualification.md':P+'qualification.md',
  R+'hypothesis-lifecycle-ops.md':P+'hypothesis-lifecycle-ops.md',
  R+'scientific-hypothesis-lifecycle-v1.md':P+'scientific-hypothesis-lifecycle-v1.md',
  'skills/rigor/SKILL.md':P+'rigor.md',
  'skills/research-run/SKILL.md':P+'research-run.md',
  R+'execution-and-delivery.md':P+'execution-and-delivery.md',
  'skills/about/references/autonomy.md':P+'autonomy.md',
  'skills/research-goal/SKILL.md':'skills/research-goal/SKILL.md',
  'skills/research-goal/references/improve-design-method.md':'skills/research-goal/references/improve-design-method.md',
  'companions/tests/check-goal-format.py':'skills/research-goal/scripts/check-goal-format.py'},
 'productivity-toolkit':{
  P+'history.md':'skills/grilling/references/history-policy.md',
  R+'scientific-hypothesis-lifecycle-v1.md':'skills/grilling/references/scientific-hypothesis-lifecycle-v1.md'},
 'sle-council-reviewer':{}}
RESEARCH={b for a,b in FROM_SLE['prompt-architect'].items() if not a.startswith('skills/prompt/')}      # 只裝一般提示詞那個技能時不載入
MANUAL={'grill-me','handoff','teach','to-questionnaire','wait-what'}
LINK=re.compile(r'\[([^\]\n]+)\]\(([^)\s<]+)\)')      # 帶 <…> 的是寫法示範，不是真的連結
PRIVATE_PATTERNS={
 'private Google Docs ID':r'docs\.google\.com/document/d/[A-Za-z0-9_-]{12,}',
 'absolute local path':r'(?i)\b[A-Z]:[\\/][\w.]',
 'research-line name':r'(?i)(?<![a-z])(?:plm|kmc)(?![a-z])|4h-sic|etch\s*pit|蝕刻坑|差排|碩論|碩班',
 'credential':r'(?i)\b(?:password|passwd|api[_-]?key|secret|token)["\x27]?\s*[:=]\s*["\x27]?[^\s"\x27<>`]{8,}',
}
CHECKS=[(n,re.compile(p.encode())) for n,p in PRIVATE_PATTERNS.items()]+[('credential' if '金鑰' in w else f'private {w}',p) for p,w in PRIVATE]

def write(path,text):
 path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding='utf-8',newline='\n')      # 三個平台產出要逐位相同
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

NOTE='整份都沒附連結的規則名、檔名和 `/sle:` 指令只在電腦上的 SLE 有，由接收者照做，這裡讀不到，也不說讀過。'
def from_sle(pkg,root,mapping=None,note=NOTE,reword=()):
 """把 SLE 的正本複製進包，連結改指包內位置。"""
 table={(SLE/a).resolve():root/b for a,b in (FROM_SLE[pkg] if mapping is None else mapping).items()}
 version=json.loads((SLE/'.claude-plugin/plugin.json').read_text(encoding='utf-8'))['version']
 for src,dst in table.items():
  s=src.read_text(encoding='utf-8')
  if src.suffix=='.md':
   def sub(m):
    url,_,anchor=m.group(2).partition('#')
    if not url or re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:',url):return m.group(0)
    t=(src.parent/url).resolve()
    assert t.exists(),f'正本的連結壞了：{src} -> {url}'
    if t not in table:return m.group(1)
    return f'[{m.group(1)}]({Path(os.path.relpath(table[t],dst.parent)).as_posix()}{"#"+anchor if anchor else ""})'
   s=LINK.sub(sub,s).replace('${CLAUDE_PLUGIN_ROOT}/companions/tests/','scripts/')
   s=s.replace('PLM/Etch Pit 等','各專案／研究線的')      # 假說契約原件不能改字，分發時才換掉研究線名稱
   for a,b in reword:s=s.replace(a,b)
   if dst.name=='SKILL.md':
    s=re.sub(r'(?m)^(# .+\n)',lambda m:f'{m.group(1)}\n> 由 SLE {version} 產生。{note}\n',s,count=1)
   elif src.name=='SKILL.md':s=front(s)[1]+'\n'
  write(dst,s)

def validate_text(root,private=()):
 """private＝准許有私人網址、路徑和研究線名稱的檔。金鑰和寫成「password: …」這種樣子的密碼，哪一份都不准。"""
 for p in files(root):
  s=p.read_text(encoding='utf-8')                       # 包裡只放文字檔，程式和純文字也掃；讀不成文字就停
  for name,pat in CHECKS:
   assert (p in private and name!='credential') or not pat.search(s.encode()),f'{name}: {p}'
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
   assert not p.is_symlink()
   z.writestr(zipfile.ZipInfo(p.relative_to(root).as_posix()),p.read_bytes(),zipfile.ZIP_DEFLATED,9)      # 不記時間，內容沒變就逐位相同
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
   if main.parent.name=='prompt' and t.relative_to(root.resolve()).as_posix() in RESEARCH:return f'{m.group(1)}（寫研究 Goal 才要看，在 research-goal 技能裡）'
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

def codex_manifest(root,manifest):
 """Agent Plugins portable manifest plus synchronized legacy Codex metadata."""
 legacy={k:manifest[k] for k in ('name','version','description','author','keywords','license')}
 legacy.update({'skills':'./skills','interface':manifest['extensions']['com.openai']['interface']})
 jsonwrite(root/'.codex-plugin/plugin.json',legacy)

def assemble_sle(root,paths,extensions):
 """網頁版 SLE：全部技能與參考檔。paths＝skills/ 底下有進版控的檔；extensions＝線上那份 plugin.json 的介面欄位，原樣沿用。"""
 from_sle('sle',root,{p:p for p in paths},'網頁可讀包內技能與參考資料。需要本機檔案、腳本、hooks 或派席時，明示缺口並交回本機，不能聲稱已執行。',
          (('C:/sle_speace','SLE 規格庫'),('蝕刻坑','材料實驗')))
 meta=json.loads((SLE/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))
 jsonwrite(root/'plugin.json',{**{k:meta[k] for k in ('name','version','description')},'$schema':'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json','extensions':extensions})
 validate_text(root)

def web_config(config: Path) -> tuple[dict,list[str]]:
 """讀 web-pack.json，回（設定，要寫進技能的使用者段落）。"""
 cfg=json.loads(config.read_text(encoding='utf-8'));here=config.resolve().parent
 path=lambda s:here/Path(s).expanduser()                   # 相對路徑從設定檔所在的資料夾算
 cfg['out']=path(cfg['out']).resolve()
 for f in cfg['files']:f['path']=path(f['path'])
 names=[f['name'] for f in cfg['files']]
 assert all(re.fullmatch(r'[\w-]+\.md',n) for n in names) and len({n.casefold() for n in names})==len(names),f'私人檔名只能是不重複的 xxx.md：{names}'
 policy=config.parent/'policy.json'
 history=(json.loads(policy.read_text(encoding='utf-8')).get('history') if policy.exists() else None) or {}
 return cfg,['','## 這位使用者','',*([f"- 設計歷史文件：{history['doc_url']}（寫入設定 `{history.get('write','ask')}`）"] if history.get('doc_url') else [])]

def build_web(config: Path) -> Path:
 """自己帳號用的網頁包，放在 <out>/<外掛版號>/prompt-architect。config：out＝輸出夾；files＝[{path, name, when}]；log＝設計成效紀錄（不進包）。"""
 cfg,lines=web_config(config);out=cfg['out']
 version=json.loads((SRC/'prompt-architect/plugin.json').read_text(encoding='utf-8'))['version']
 assert re.fullmatch(r'\d+\.\d+\.\d+',version),f'版號格式不對：{version}'
 final=(out/version/'prompt-architect').resolve()          # 中間有資料夾連結時，看真正會寫到哪裡
 for p in (out,final):                                    # 暫存夾開在 out 裡，兩個位置都要看
  assert not p.is_relative_to(SLE) and not any((d/'.git/HEAD').is_file() or (d/'.git').is_file() for d in (p,*p.parents)),f'私人內容不能寫進公開倉庫或任何 git 專案：{p}'
 if final.exists():raise SystemExit(f'這個版號已經產生過。SLE 的檔改了就升 source/prompt-architect/plugin.json 的版號。只改私人檔就先把這份移走。都沒改就直接用：{final}')
 out.mkdir(parents=True,exist_ok=True)
 with tempfile.TemporaryDirectory(prefix='.build-',dir=out) as tmp:      # 檢查過才改名過去；失敗時整夾清掉，不留半份也不留私人內容
  assemble_web(Path(tmp)/'prompt-architect',cfg['files'],lines)
  final.parent.mkdir(exist_ok=True)
  (Path(tmp)/'prompt-architect').rename(final)      # 同一顆磁碟上改名，別的程序搶先建好就失敗，不會混在一起
 return final

def assemble_web(root,private_files,lines):
 private=[root/P/f['name'] for f in private_files]
 def section(prefix):return '\n'.join([*lines,*[f"- {f['when']}：先讀[這份]({prefix}{f['name']})" for f in private_files]])+'\n'
 shutil.copytree(SRC/'prompt-architect',root)
 from_sle('prompt-architect',root)
 codex_manifest(root,json.loads((root/'plugin.json').read_text(encoding='utf-8')))
 validate_text(root)                                      # 還沒加私人內容時要和公開包一樣乾淨
 mains={root/'skills/prompt/SKILL.md':'references/',root/'skills/research-goal/SKILL.md':'../prompt/references/'}
 for p,prefix in mains.items():write(p,p.read_text(encoding='utf-8')+section(prefix))
 for f,p in zip(private_files,private):                 # 私人檔的相對連結在包裡打不開，只留文字
  assert not p.exists(),f'和包裡原有的檔同名：{p.name}'
  write(p,LINK.sub(lambda m:m.group(0) if re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:|#',m.group(2)) else m.group(1),Path(f['path']).read_text(encoding='utf-8')))
 validate_text(root,{*private,*mains})

def build(WORK: Path, OUT: Path) -> list[dict]:
 OUT.mkdir()
 results=[]
 for pkg in PACKAGES:
  root=WORK/pkg;shutil.copytree(SRC/pkg,root);from_sle(pkg,root)
  manifest=json.loads((root/'plugin.json').read_text());v=manifest['version']
  if not re.fullmatch(r'\d+\.\d+\.\d+',v):raise ValueError(v)
  expected=set(x.parent.name for x in root.glob('skills/*/SKILL.md'))
  assert len(expected)=={'prompt-architect':2,'productivity-toolkit':8,'sle-council-reviewer':3}[pkg]
  for p in root.glob('skills/*/SKILL.md'):
   m,_=front(p.read_text());assert m['name']==p.parent.name
  codex_manifest(root,manifest)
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
 report=['# 公開版分發清單','', '提示詞架構師的技能取自 SLE 的 skills/，其餘取自 source/。三個外掛各有 GPT/Codex 與 Claude 一包；Gemini 每技能一包。','靜態驗證：JSON、YAML、技能名、相對引用、私人識別碼掃描、ZIP 內容與 CRC 均通過；未實際安裝、呼叫 Google Docs 或執行模型。','']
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
 if sys.argv[1:2]==['--web']:
  print('PASS:',build_web(Path(sys.argv[2]) if len(sys.argv)>2 else Path.home()/'.sle/web-pack.json'));raise SystemExit
 temp=Path(tempfile.gettempdir())
 if temp.stat().st_dev!=BASE.stat().st_dev:raise SystemExit('請將 TMPDIR 設為和 companions 同磁碟的暫存區')
 work=Path(tempfile.mkdtemp(prefix='companions-',dir=temp))
 rows=build(work,work/'exports')
 if len(rows)!=19 or len({r['file'] for r in rows})!=19:raise ValueError('應有 19 個不同的 ZIP')
 publish(work/'exports',BASE/'exports')
 print('PASS:',len(rows),'archives;',sum(r['skills'] for r in rows),'packaged skill instances; no private identifiers or missing relative Markdown links')
 for r in rows: print(r['file'],r['files'],r.get('inlined_documents',''),r.get('skill_bytes',''))
