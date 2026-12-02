'use strict';
const geometry = JSON.parse(document.getElementById('geometry').textContent);
const candidates = Object.fromEntries(geometry.candidates.map(c => [c.id, c]));
const $ = id => document.getElementById(id);
const media = matchMedia('(prefers-reduced-motion: reduce)');
let selected = 'open';
let elapsed = 0;
let playing = false;
let frame = null;
let last = 0;
let animatedFrame = false;
let userReduced = false;
function reduced() { return media.matches || userReduced; }
function corePosition(c, seconds) {
  const phase = Math.asin(-c.bias / c.amplitude);
  return [c.core[0] + c.bias + c.amplitude * Math.sin(seconds * Math.PI * 2 / 3 + phase), c.core[1]];
}
function renderMark(svg, c, point, working, seconds) {
  const [x,y] = point;
  svg.querySelectorAll('[data-rod]').forEach((line,i) => {
    const [ax,ay] = c.anchors[i];
    const length = Math.hypot(ax-x,ay-y);
    const p = c.id === 'original' && !working && x === c.core[0] ? c.static_endpoints[i] : [x+(ax-x)*c.inner[i]/length,y+(ay-y)*c.inner[i]/length];
    for (const [key,value] of Object.entries({x1:p[0],y1:p[1],x2:ax,y2:ay,'stroke-width':c.stroke})) line.setAttribute(key,String(value));
  });
  const core = svg.querySelector('[data-core]');
  const [outer,inner] = c.ring;
  for (const [key,value] of Object.entries({cx:x,cy:y,r:(outer+inner)/2,'stroke-width':outer-inner})) core.setAttribute(key,String(value));
  const dots = svg.querySelector('[data-dots]');
  if (dots) {
    dots.style.display = working ? '' : 'none';
    core.style.display = working ? 'none' : '';
    dots.querySelectorAll('[data-dot]').forEach((dot,i) => {
      const angle = i*Math.PI*2/12;
      const wave = Math.sin(angle-seconds*Math.PI);
      const breath = 1+0.08*Math.sin(seconds*Math.PI);
      dot.setAttribute('cx',String(x+Math.cos(angle)*(outer+inner)/2));
      dot.setAttribute('cy',String(y+Math.sin(angle)*(outer+inner)/2));
      dot.setAttribute('r',String((8.5+3.5*wave)*(outer-inner)/30*breath));
    });
  }
}
function draw() {
  const c = candidates[selected];
  renderMark($('lab-mark').querySelector('svg'), c, animatedFrame && !reduced() ? corePosition(c,elapsed) : c.core, animatedFrame && !reduced(), elapsed);
  $('timeline').value = String(elapsed);
  $('time').textContent = elapsed.toFixed(2)+' s';
}
function stop() {
  playing = false;
  if (frame !== null) cancelAnimationFrame(frame);
  frame = null;
  $('play').textContent = '播放关系动效';
  $('play').setAttribute('aria-pressed','false');
}
function tick(now) {
  if (!playing) return;
  if (last) elapsed = (elapsed+(now-last)/1000)%6;
  last = now;
  draw();
  frame = requestAnimationFrame(tick);
}
function phaseStudies() {
  const c = candidates[selected];
  const container = $('phases');
  container.replaceChildren();
  for (const [label,x] of [['左摆',c.core[0]+c.bias-c.amplitude],['静止',c.core[0]],['右摆',c.core[0]+c.bias+c.amplitude]]) {
    const figure = document.createElement('figure');
    const svg = $('lab-mark').querySelector('svg').cloneNode(true);
    renderMark(svg,c,[x,c.core[1]],false,0);
    const caption = document.createElement('figcaption');
    caption.textContent=label;
    figure.append(svg,caption);container.append(figure);
  }
}
function syncReduced() {
  $('reduce').checked = reduced();
  $('reduce').disabled = media.matches;
  $('play').disabled = reduced();
  $('timeline').disabled = reduced();
  if (reduced()) { stop(); animatedFrame=false;elapsed=0;draw(); }
  $('motion-status').textContent = reduced() ? '已减少动态：使用静态标志，状态信息继续由文字表达。' : '静态标志。播放用于观察关系，不表示真实任务进度。';
}
document.querySelectorAll('[data-candidate]').forEach(button => button.addEventListener('click', () => {
  stop();selected=button.dataset.candidate;elapsed=0;animatedFrame=false;
  document.querySelectorAll('[data-candidate]').forEach(b => b.setAttribute('aria-pressed',String(b===button)));
  $('candidate-name').textContent=candidates[selected].name;
  $('candidate-description').textContent=candidates[selected].description;
  $('vector-link').href='assets/'+selected+'-comparison.svg';
  phaseStudies();draw();syncReduced();
}));
$('play').addEventListener('click', () => {
  if (playing) { stop();$('motion-status').textContent='已暂停，保留当前形态。';return; }
  if (reduced()) return;
  playing=true;animatedFrame=true;last=0;
  $('play').textContent='暂停';$('play').setAttribute('aria-pressed','true');
  $('motion-status').textContent='核心移动，三个部分保持联系。仅为品牌动效示意。';
  frame=requestAnimationFrame(tick);
});
$('reset').addEventListener('click',()=>{stop();elapsed=0;animatedFrame=false;draw();syncReduced();});
$('timeline').addEventListener('input',()=>{stop();elapsed=Number($('timeline').value);animatedFrame=true;draw();$('motion-status').textContent='已定位到选定时间。';});
$('grid').addEventListener('change',()=>{$('lab-stage').classList.toggle('grid-on',$('grid').checked);});
$('reduce').addEventListener('change',()=>{userReduced=$('reduce').checked;syncReduced();});
media.addEventListener('change',syncReduced);
document.addEventListener('visibilitychange',()=>{if(document.hidden&&playing){stop();$('motion-status').textContent='页面离开前已暂停，保留当前形态。';}});
$('theme').addEventListener('click',()=>{const dark=document.documentElement.dataset.theme!=='dark';document.documentElement.dataset.theme=dark?'dark':'light';$('theme').textContent=dark?'切换浅色':'切换深色';$('theme').setAttribute('aria-pressed',String(dark));});
document.querySelectorAll('[data-scene]').forEach(button=>button.addEventListener('click',()=>{
  document.querySelectorAll('[data-scene]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  $('scene').style.setProperty('--scene','var(--scene-'+button.dataset.scene+')');
  $('scene').setAttribute('aria-label',button.textContent);
}));
document.querySelectorAll('[data-application]').forEach(button=>button.addEventListener('click',()=>{
  document.querySelectorAll('[data-application]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  document.querySelectorAll('[data-panel]').forEach(panel=>panel.hidden=panel.dataset.panel!==button.dataset.application);
}));
const workStates={done:['我把这句抽象介绍改成了具体的汇报场景。原文保留，你可以逐句比较。','已完成 · 等你查看'],working:['正在对照原文，整理需要改清楚的地方。','处理中 · 尚未完成'],waiting:['两种开头各有侧重。可以先突出实际收获，也可以保留你原来的提问。','待你选择 · 已暂停继续'],error:['这次没有拿到完整结果。你的原文仍保留，可以检查连接后再试。','遇到问题 · 未确认完成']};
document.querySelectorAll('[data-work-state]').forEach(button=>button.addEventListener('click',()=>{
  document.querySelectorAll('[data-work-state]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  const key=button.dataset.workState;
  $('work-copy').textContent=workStates[key][0];$('work-status').textContent=workStates[key][1];
  $('work-status').style.color=key==='error'?'var(--danger)':'';
  $('review-toggle').hidden=key!=='done';$('revision').hidden=true;$('review-toggle').setAttribute('aria-expanded','false');
}));
$('review-toggle').addEventListener('click',()=>{const expanded=$('review-toggle').getAttribute('aria-expanded')!=='true';$('review-toggle').setAttribute('aria-expanded',String(expanded));$('revision').hidden=!expanded;});
phaseStudies();syncReduced();draw();
