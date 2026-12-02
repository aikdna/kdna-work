#!/usr/bin/env python3
"""Build the standalone family study from existing assets and explicit geometry."""
import base64
import copy
import hashlib
import html
import json
import math
from pathlib import Path
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ASSETS = ROOT / 'kdna-work/surfaces/gui/src/assets'
GEOMETRY = json.loads((HERE / 'geometry.json').read_text())
CANDIDATES = {c['id']: c for c in GEOMETRY['candidates']}
SHARED_VIEW = '170 165 665 665'
INPUTS = []

def read(path):
    data = path.read_bytes()
    INPUTS.append({'path': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(data).hexdigest()})
    return data

def svg(candidate='open', *, micro=False, core_x=None, view='0 0 1000 1000', label=None, color=None, dots=False, optical=None):
    c = copy.deepcopy(CANDIDATES[candidate])
    if micro:
        c.update({k: GEOMETRY['micro_candidate'][k] for k in ('ring', 'stroke', 'inner')})
    if optical:
        c.update(optical)
    x, y = c['core']
    if core_x is not None:
        x = core_x
    accessible = f'role="img" aria-label="{html.escape(label)}"' if label else 'aria-hidden="true"'
    result = [f'<svg xmlns="http://www.w3.org/2000/svg" class="mark" viewBox="{view}" {accessible} fill="none" stroke="currentColor"' + (f' style="color:{color}"' if color else '') + '>']
    for i, ((ax, ay), inner) in enumerate(zip(c['anchors'], c['inner'])):
        length = math.hypot(ax-x, ay-y)
        ix, iy = x + (ax-x)*inner/length, y + (ay-y)*inner/length
        if candidate == 'original' and core_x is None:
            ix, iy = c['static_endpoints'][i]
        result.append(f'<line data-rod="{i}" x1="{ix:.5f}" y1="{iy:.5f}" x2="{ax}" y2="{ay}" stroke-width="{c["stroke"]}" stroke-linecap="round"/>')
    outer, inner = c['ring']
    result.append(f'<circle data-core="" cx="{x}" cy="{y}" r="{(outer+inner)/2}" stroke-width="{outer-inner}"/>')
    if dots:
        result.append('<g data-dots="" fill="currentColor" stroke="none" style="display:none">' + ''.join('<circle data-dot="" r="8.5"/>' for _ in range(12)) + '</g>')
    result.append('</svg>')
    return ''.join(result)

def file_svg(size=24, tile=False):
    """File container + the shared core/rod geometry; never an unrelated K."""
    if tile:
        head = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="80" viewBox="0 0 64 80" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">'
        paper = '<path d="M41 4H11a5 5 0 0 0-5 5v62a5 5 0 0 0 5 5h42a5 5 0 0 0 5-5V21z" fill="var(--file-paper, #fff)" stroke="var(--file-border, #d8dce1)" stroke-width="1.6"/><path d="M41 4v12a5 5 0 0 0 5 5h12" stroke="var(--file-border, #d8dce1)" stroke-width="1.6"/>'
        transform, optical = 'translate(2.2 18) scale(.061)', None
    elif size == 16:
        head = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">'
        paper = '<path d="M10 1.5H4a1.5 1.5 0 0 0-1.5 1.5v10A1.5 1.5 0 0 0 4 14.5h8a1.5 1.5 0 0 0 1.5-1.5V5z" stroke-width="1.15"/>'
        transform = 'translate(2.2 3.3) scale(.012)'
        optical = {'ring':[100,38],'stroke':110,'inner':[185,190,190]}
    else:
        head = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">'
        paper = '<path d="M14.5 2.5H6a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" stroke-width="1.6"/><path d="M14.5 2.5V8H20" stroke-width="1.6"/>'
        transform = 'translate(3 5.7) scale(.018)'
        optical = {'ring':[90,44],'stroke':90,'inner':[175,185,185]}
    glyph = svg(optical=optical).split('>',1)[1].rsplit('</svg>',1)[0]
    return head + paper + f'<g data-family="shared-core-rods" transform="{transform}">' + glyph + '</g></svg>'

def main():
    files = ASSETS / 'icons/files'
    # Shared candidate files are generated here, so the book and asset library cannot drift.
    for name, value in [('file-kdna.svg',file_svg()),('file-kdna-small.svg',file_svg(16)),('file-kdna-tile.svg',file_svg(tile=True))]:
        (files/name).write_text(value+'\n')
    catalog = json.loads((files/'catalog.json').read_text())
    catalog['kdna_identity'] = 'Folded document container + shared KDNA core-and-three-rods symbol. Same family identity as the brand, distinct file role; geometry is a design candidate.'
    catalog['geometry_source'] = '../../../../../../../brand/system/geometry.json'
    catalog['generator'] = '../../../../../../../brand/system/build.py'
    catalog['optical_variants'] = {'16':'Simplified file outline; wider core wall and rods for the inset symbol.', '24':'Folded outline; dedicated heavier inset core/rods.', 'tile':'Shared standard symbol in a portrait document.'}
    for item in catalog['types']:
        if item['id'] == 'kdna':
            item['source'] = 'Shared KDNA core-and-rods geometry in a document container; Owner correction 2026-10-04'
            item['sha256'] = hashlib.sha256((files/item['file']).read_bytes()).hexdigest()
    (files/'catalog.json').write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+'\n')
    base_css = read(ASSETS / 'visual-system/tokens.css').decode()
    tokens = json.loads(read(ASSETS / 'visual-system/tokens.json'))
    read(ASSETS / 'visual-system/visual-dna.json')
    font = base64.b64encode(read(ROOT / 'kdna-work/surfaces/gui/src/fonts/manrope-700.woff2')).decode()
    font_license = read(HERE / 'licenses/Manrope-OFL.txt').decode()
    font_css = '/* Embedded font license:\n' + font_license + '\n*/\n@font-face{font-family:Manrope;src:url(data:font/woff2;base64,' + font + ') format("woff2");font-weight:700;font-display:swap}'
    scene_css = ':root{'
    for scene in ('judgment-co-create', 'careful-revision', 'content-repurpose'):
        data = base64.b64encode(read(ASSETS / f'illustrations/line/{scene}.png')).decode()
        scene_css += f'--scene-{scene}:url("data:image/png;base64,{data}");'
    scene_css += '}'
    filemark = read(ASSETS / 'icons/files/file-kdna.svg').decode().replace('<svg ', '<svg class="filemark" aria-hidden="true" ')
    documentmark = read(ASSETS / 'icons/files/file-document-tile.svg').decode().replace('<svg ', '<svg class="filemark" aria-hidden="true" ')
    read(ROOT / 'brand/svg-sources/kdnawork-logo-full.svg')
    read(ROOT / 'brand/kdnawork-working.html')
    read(ROOT / 'brand/kdnawork-judgment.html')
    exports = HERE / 'assets'
    exports.mkdir(exist_ok=True)
    for name, c in CANDIDATES.items():
        (exports / f'{name}-comparison.svg').write_text(svg(name, label=c['name']+'：设计比较', color='#17191c'))
    for name, color in [('ink','#17191c'),('inverse','#e6e8eb')]:
        (exports / f'kdna-shared-{name}.svg').write_text(svg(view=SHARED_VIEW, label='KDNA：共享标志设计候选', color=color))
        (exports / f'kdna-shared-micro-{name}.svg').write_text(svg(micro=True, view=SHARED_VIEW, label='KDNA：微型标志设计候选', color=color))
    app = svg(label='KDNA Work：应用图标设计候选', color='#f5f6f7').replace('><line', '><rect x="24" y="24" width="952" height="952" rx="220" fill="#17191c" stroke="none"/><line', 1)
    (exports / 'kdna-work-app.svg').write_text(app)
    (exports / 'kdna-file.svg').write_text(filemark)
    (exports / 'kdna-file-small.svg').write_text(file_svg(16)+'\n')
    (exports / 'kdna-file-tile.svg').write_text(file_svg(tile=True)+'\n')
    cards = ''.join(f'<button class="candidate" data-candidate="{c["id"]}" aria-pressed="{str(c["id"] == "open").lower()}"><i class="selected-indicator" aria-hidden="true"></i>{svg(c["id"])}<strong>{c["name"]}</strong><span>{c["subtitle"]}</span></button>' for c in CANDIDATES.values())
    micros = ''.join(f'<div class="micro-unit"><div class="micro-pair"><span style="width:{size}px;height:{size}px">{svg(view=SHARED_VIEW)}</span><span style="width:{size}px;height:{size}px">{svg(micro=True,view=SHARED_VIEW)}</span></div><small>{size} px</small></div>' for size in (16,20,24,32,48))
    file_sizes = ''.join(f'<div class="micro-unit"><span style="width:{size}px;height:{size}px">'+file_svg(16 if size==16 else 24).replace('<svg ','<svg class="filemark" aria-hidden="true" style="width:100%;height:100%" ')+f'</span><small>{size} px</small></div>' for size in (16,24,32,48))
    document = (HERE / 'template.html').read_text()
    replacements = {'CSS': base_css + font_css + scene_css + (HERE / 'system.css').read_text(), 'GEOMETRY':json.dumps(GEOMETRY, ensure_ascii=False), 'SCRIPT':(HERE/'system.js').read_text(), 'MARK':svg(view=SHARED_VIEW), 'HERO_MARK':svg(), 'FILE':filemark, 'FILE_SIZES':file_sizes, 'DOCUMENT':documentmark, 'CANDIDATES':cards, 'MICROS':micros, 'LAB':svg(dots=True)}
    for key, value in replacements.items():
        document = document.replace('@@'+key+'@@', value)
    if '@@' in document:
        raise ValueError('Unexpanded template placeholder')
    (HERE / 'index.html').write_text(document)
    roles = {'status':'Design proposal; neutral roles reuse the existing product projection; auxiliary colors have explicit family overrides.', 'source':'../../kdna-work/surfaces/gui/src/assets/visual-system/tokens.json', 'source_sha256': hashlib.sha256((ASSETS/'visual-system/tokens.json').read_bytes()).hexdigest(), 'shared_roles':{'brand-ink':'ink','brand-paper':'panel','brand-ground':'paper','brand-secondary':'muted','brand-action':'accent','brand-action-fill':'accent-fill (fallback accent)','brand-rule':'line'}, 'typography':{'wordmark':'Manrope 700','reading':'Existing system sans stack','product':{'body':14,'title':24,'display':40},'editorial':{'body':18,'display':'40–80, responsive'}},'spacing':{'unit':4,'editorial_section':112,'mobile_section':66},'motion':{'interaction':'existing 120ms / 180ms tokens','signature':GEOMETRY['working_motion'],'reduced':'Static, no point wave; state text remains visible'},'family':'KDNA shared symbol; Work app container + name; .kdna file object; named assistant identity stays separate.'}
    roles['base_design_dna'] = '../../kdna-work/surfaces/gui/src/assets/visual-system/visual-dna.json'
    roles['design_style'] = {'mood':'quiet, precise, open, human', 'composition':'generous editorial whitespace; focused product density', 'imagery':'existing transparent line illustration originals', 'voice':'plain, specific, evidence-aligned'}
    roles['visual_effects'] = {'canvas':False,'webgl':False,'particles':False,'glass':False,'signature':'SVG coupled core and rods; user-started only','ordinary_interface':'static identity plus explicit state text'}
    roles['family_palette'] = {'neutral':'white / black / gray dominate; start with 90%+ neutral for brand compositions, not a content rule', 'blue':'#002FA7 digital Klein-direction sample for action and information emphasis', 'blue_dark_text':'#91AAFF for readable small text in dark mode', 'orange':'#DC6628 sparse brand emphasis; #FF9A61 dark counterpart', 'status':'Success, warning and failure keep their independent meanings', 'scope':'This standalone family proposal overrides the accent locally; production token source is unchanged.'}
    roles['warm_accent'] = {'purpose':'Sparse brand emphasis; not a status color', 'light':{'signal':'#dc6628','text':'#a63e12','soft':'#fff1e8'},'dark':{'signal':'#ff9a61','text':'#ffae7c','soft':'#35261e'},'allowed':['hero core','small palette specimen'],'not_default':['body text','document symbol','large page background','success/error indicators']}
    (HERE/'roles.json').write_text(json.dumps(roles,ensure_ascii=False,indent=2)+'\n')
    (HERE/'source-manifest.json').write_text(json.dumps({'status':'Existing input assets are embedded byte-for-byte; vector candidates generated from geometry.json. Third-party marks excluded.','sources':sorted({i['path']:i for i in INPUTS}.values(),key=lambda i:i['path'])},ensure_ascii=False,indent=2)+'\n')
    names = ['index.html','README.md','research.md','VALIDATION.md','geometry.json','roles.json','source-manifest.json','system.css','system.js','template.html','build.py']
    with zipfile.ZipFile(HERE/'kdna-visual-system.zip','w',zipfile.ZIP_DEFLATED) as archive:
        for path in [HERE/n for n in names] + sorted(exports.glob('*.svg')) + sorted((HERE/'licenses').glob('*')):
            if not path.exists():
                raise FileNotFoundError(f'Required delivery file missing: {path.name}')
            archive.write(path, path.relative_to(HERE))
    print(json.dumps({'html_bytes':(HERE/'index.html').stat().st_size,'vector_candidates':len(list(exports.glob('*.svg'))),'existing_inputs':len(INPUTS)}, ensure_ascii=False))

if __name__ == '__main__':
    main()
