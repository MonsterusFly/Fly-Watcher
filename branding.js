/* Shared branding rendering; all values are bounded server-side. */
window.FWBranding=(()=>{
 const layer=document.createElement('div');layer.id='fwBrandingLayer';layer.setAttribute('aria-hidden','true');Object.assign(layer.style,{position:'fixed',inset:'0',zIndex:'-1',pointerEvents:'none'});document.body.prepend(layer);
 document.body.style.isolation='isolate';
 let objectURL=null,revision=0;
 function url(key,meta){return '/branding/assets/'+encodeURIComponent(key)+'?v='+encodeURIComponent(meta.version)}
 async function background(style,key,assets,headers={}){
  const rev=++revision;
  if(objectURL){URL.revokeObjectURL(objectURL);objectURL=null}
  layer.style.backgroundImage='none';if(!style)return;
  layer.style.opacity=String(style.opacity/100);layer.style.filter='blur('+style.blur+'px)';layer.style.backgroundPosition=style.position;layer.style.backgroundSize=style.scale==='repeat'?'auto':style.scale;layer.style.backgroundRepeat=style.scale==='repeat'?'repeat':'no-repeat';
  if(style.mode==='gradient')layer.style.backgroundImage='linear-gradient('+style.angle+'deg,'+style.color_a+','+style.color_b+')';
  if(style.mode==='dots'){layer.style.backgroundImage='radial-gradient('+style.color_b+' 1px, transparent 1px)';layer.style.backgroundSize='20px 20px';layer.style.backgroundRepeat='repeat'}
  if(style.mode==='grid'){layer.style.backgroundImage='linear-gradient('+style.color_b+' 1px,transparent 1px),linear-gradient(90deg,'+style.color_b+' 1px,transparent 1px)';layer.style.backgroundSize='24px 24px';layer.style.backgroundRepeat='repeat'}
  if(style.mode==='image'&&assets[key]){
   let src=url(key,assets[key]);
   if(Object.keys(headers).length){try{const r=await fetch(src,{headers});if(!r.ok||rev!==revision)return;const blob=await r.blob();if(rev!==revision)return;objectURL=URL.createObjectURL(blob);src=objectURL}catch(e){return}}
   if(rev===revision)layer.style.backgroundImage='url("'+src+'")';
  }
 }
 function identity(assets){
  const mark=document.getElementById('brandMark');let logo=document.getElementById('fwBrandLogo');
  if(assets.logo){if(!logo){logo=document.createElement('img');logo.id='fwBrandLogo';logo.alt='Server logo';Object.assign(logo.style,{width:'44px',height:'44px',objectFit:'contain',flexShrink:'0'});mark.before(logo)}logo.src=url('logo',assets.logo);logo.hidden=false;mark.style.display='none'}
  else{if(logo)logo.remove();mark.style.display=''}
  let icon=document.getElementById('fwBrandIcon');if(assets.favicon){if(!icon){icon=document.createElement('link');icon.id='fwBrandIcon';icon.rel='icon';icon.type='image/webp';document.head.append(icon)}icon.href=url('favicon',assets.favicon)}else if(icon)icon.remove();
 }
 return {background,identity,url};
})();