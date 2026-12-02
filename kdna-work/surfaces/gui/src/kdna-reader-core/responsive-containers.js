// Preserve the reading-column breakpoints without CSS size containment.
// Width comes only from ResizeObserver's delivered content box, never a layout read.
const regions=Object.freeze([
  {selector:'.issue-reading',attribute:'data-reader-issue-layout',maximum:740},
  {selector:'.mechanism-components',attribute:'data-reader-mechanism-layout',maximum:520},
]);
export function createResponsiveContainers({ResizeObserver:Observer=globalThis.ResizeObserver}={}) {
  const targets=new Map();let destroyed=false;
  const observer=new Observer(entries=>{
    if(destroyed)return;
    for(const {target,contentRect} of entries){
      const region=targets.get(target);
      if(!region||!target.isConnected)continue;
      const width=contentRect.width;
      if(!Number.isFinite(width)||width<0)continue;
      const layout=width<=region.maximum?'stacked':'wide';
      if(region.layout===layout)continue;
      region.layout=layout;
      target.setAttribute(region.attribute,layout);
    }
  });
  function disconnect(){observer.disconnect();targets.clear();}
  return Object.freeze({
    disconnect,
    observe(root){
      disconnect();if(destroyed)return;
      for(const region of regions){
        const target=root.querySelector(region.selector);
        if(!target)continue;
        targets.set(target,{...region,layout:null});
        observer.observe(target,{box:'content-box'});
      }
    },
    destroy(){if(destroyed)return;destroyed=true;disconnect();},
  });
}
