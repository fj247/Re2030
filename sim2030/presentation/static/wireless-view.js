(function(root){
 'use strict';
 const $=id=>document.getElementById(id);
 const chartTitles={
  spectrum:'平均功率谱',
  search:'PRN 码延迟—多普勒相关搜索图',
  correlation:'相关峰局部放大切片'
 };
 let inScene=false, polling=false, loaded=false, chartKey=null;
 async function api(path,body){
  const options=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  const response=await fetch('/api/wireless'+path,options);
  const value=await response.json();
  if(!response.ok||value.error)throw Error(value.error||`HTTP ${response.status}`);
  return value;
 }
 function notice(message){$('wireless-notice').textContent=message;}
 function renderCharts(data){
  const region=document.createElement('div');
  region.className='wireless-chart-region';
  for(const [kind,title] of Object.entries(chartTitles)){
   const figure=document.createElement('figure');
   figure.className='wireless-chart-card';
   const label=document.createElement('figcaption');
   label.textContent=title;
   const plot=document.createElement('div');
   plot.className='wireless-chart';
   if(data[kind]&&!Array.isArray(data[kind]))root.WirelessCharts.mount(plot,data[kind]);
   else plot.textContent='采样不足';
   figure.append(label,plot);
   region.append(figure);
  }
  $('wireless-tasks').replaceChildren(region);
 }
 function key(snapshot){
  return snapshot.chart_version?`${snapshot.monitor.run_id}/${snapshot.chart_version}`:null;
 }
 function renderStatus(snapshot){
  const monitor=snapshot.monitor;
  const phase={running:'正在采集',paused:'采集已暂停',finished:'采集已结束',failed:'采集异常'};
  const progress=monitor?` · 已保存 ${((monitor.bytes??0)/1048576).toFixed(1)} MiB · ${monitor.volumes??0} 个分卷`:'';
  $('wireless-monitor-status').textContent=monitor?
   `${phase[monitor.phase]??'监测就绪'}${progress}${monitor.error?' · '+monitor.error:''}`:'推演开始后自动采集';
  const analysis={
   waiting:'等待首个分卷完成',
   queued:'等待图表分析',
   waiting_connection:'等待后台分析连接',
   working:'正在分析监测图表',
   failed:'监测图表分析失败，请检查后台日志。'
  };
  $('wireless-analysis-status').textContent=analysis[monitor?.analysis]??'';
 }
 async function refresh(){
  if(!inScene||polling)return;
  polling=true;
  try{
   let snapshot=await api('');
   if(!inScene)return;
   if(!loaded){
    $('wireless-directory').value=snapshot.settings.output_directory;
    loaded=true;
   }
   renderStatus(snapshot);
   if(key(snapshot)!==chartKey&&snapshot.chart_version){
    snapshot=await api('/charts');
    if(!inScene)return;
    renderStatus(snapshot);
    if(snapshot.charts){
     renderCharts(snapshot.charts);
     chartKey=key(snapshot);
    }
   }
   if(!snapshot.chart_version&&chartKey!==null){
    $('wireless-tasks').replaceChildren();
    chartKey=null;
   }
  }catch(error){
   if(inScene)notice(error.message);
  }finally{
   polling=false;
  }
 }
 function open(){
  $('wireless-panel').hidden=false;
  refresh();
 }
 function scene(enabled){
  const changed=inScene!==enabled;
  inScene=enabled;
  $('wireless-recover').hidden=!enabled;
  if(!changed)return;
  if(!enabled){
   $('wireless-panel').hidden=true;
   $('wireless-tasks').replaceChildren();
   chartKey=null;
  }else refresh();
 }
 function bind(){
  $('wireless-close').onclick=()=>{$('wireless-panel').hidden=true;};
  $('wireless-recover').onclick=open;
  $('wireless-settings').onsubmit=async event=>{
   event.preventDefault();
   try{
    await api('/settings',{output_directory:$('wireless-directory').value.trim()});
    notice('保存位置已设置。');
    refresh();
   }catch(error){notice(error.message);}
  };
  $('wireless-pick').onclick=async()=>{
   notice('请在本机窗口中选择保存位置。');
   try{
    const result=await api('/pick-directory',{});
    if(result.path)$('wireless-directory').value=result.path;
    notice(result.path?'目录已选择，请保存设置。':'已取消选择。');
   }catch(error){notice(error.message);}
  };
  let drag;const panel=$('wireless-panel'),handle=$('wireless-handle');
  handle.addEventListener('pointerdown',e=>{if(e.target.closest('button')||e.button!==0)return;const b=panel.getBoundingClientRect();drag={x:e.clientX,y:e.clientY,left:b.left,top:b.top};handle.setPointerCapture(e.pointerId);});
  handle.addEventListener('pointermove',e=>{if(!drag)return;panel.style.left=Math.max(0,Math.min(innerWidth-panel.offsetWidth,drag.left+e.clientX-drag.x))+'px';panel.style.top=Math.max(0,Math.min(innerHeight-40,drag.top+e.clientY-drag.y))+'px';panel.style.right='auto';});
  handle.addEventListener('pointerup',()=>{drag=null;});handle.addEventListener('pointercancel',()=>{drag=null;});
  setInterval(refresh,1500);
 }
 root.WirelessView={open,scene,bind};
})(window);
