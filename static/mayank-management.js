/* Mayank AI trade-management overlay: alerts/plan only; never places or manages exchange orders. */
(function(){
  const fmt=v=>Number.isFinite(v)?new Intl.NumberFormat('en-US',{maximumFractionDigits:2}).format(v):'—';
  const originalRecord=window.recordAiSignal;
  if(typeof originalRecord==='function'){
    window.recordAiSignal=function(agent,symbol,side,entry,stop,target,candleTime,triggered){
      if(agent==='Mayank AI' && Number.isFinite(Number(entry)) && Number.isFinite(Number(stop))){
        target=Number(entry)+Number(side)*Math.abs(Number(entry)-Number(stop))*1.5;
      }
      return originalRecord(agent,symbol,side,entry,stop,target,candleTime,triggered);
    };
  }
  function render(){
    const host=document.getElementById('mayankTradePlan');
    const target=document.getElementById('mayankTarget');
    const entryEl=document.getElementById('mayankEntry');
    const stopEl=document.getElementById('mayankStop');
    const decision=document.getElementById('mayankDecision');
    if(!host||!target||!entryEl||!stopEl||!decision)return;
    let panel=document.getElementById('mayankManagementRule');
    if(!panel){
      panel=document.createElement('div');panel.id='mayankManagementRule';panel.className='card';
      panel.innerHTML='<h2>Trade management · Partial booking + trailing SL</h2><div id="mayankManagementDetails" class="muted"></div><div class="note">Analysis and alerts only. Mayank AI does not place orders, book quantity, or modify exchange stop-loss orders.</div>';
      host.parentNode.insertBefore(panel,host.nextSibling);
    }
    const side=String(decision.textContent||'').includes('BUY')?1:String(decision.textContent||'').includes('SELL')?-1:0;
    const entry=Number(String(entryEl.textContent).replace(/,/g,'')),stop=Number(String(stopEl.textContent).replace(/,/g,''));
    if(!side||!Number.isFinite(entry)||!Number.isFinite(stop)||entry<=0||stop<=0||entry===stop){
      target.textContent='—';
      document.getElementById('mayankManagementDetails').textContent='No qualified directional setup. Waiting for entry, structural stop and completed-candle confirmation.';
      return;
    }
    const risk=Math.abs(entry-stop),t1=entry+side*risk*1.5,t2=entry+side*risk*3;
    target.textContent=fmt(t1);
    let t2el=document.getElementById('mayankTarget2');
    if(!t2el){
      const card=document.createElement('div');card.className='card';
      card.innerHTML='<h3>Target 2 · 3R</h3><div class="value" id="mayankTarget2">—</div>';
      const riskCard=document.getElementById('mayankRisk')?.parentElement;
      if(riskCard&&riskCard.parentElement)riskCard.parentElement.insertBefore(card,riskCard.nextSibling);
    }
    t2el=document.getElementById('mayankTarget2');if(t2el)t2el.textContent=fmt(t2);
    document.getElementById('mayankManagementDetails').innerHTML=
      '<div class="feedrow"><span>Entry</span><b>'+fmt(entry)+'</b></div>'+
      '<div class="feedrow"><span>Initial structural SL</span><b>'+fmt(stop)+'</b></div>'+
      '<div class="feedrow"><span>T1 · 1.5R</span><b>'+fmt(t1)+' · close 50%</b></div>'+
      '<div class="feedrow"><span>After T1</span><b>Move remaining 50% SL to breakeven · '+fmt(entry)+'</b></div>'+
      '<div class="feedrow"><span>T2 · 3R</span><b>'+fmt(t2)+' · close remaining 50%</b></div>'+
      '<div class="feedrow"><span>Before T2</span><b>Trail SL behind confirmed 5m swing structure after candle close</b></div>'+
      '<div class="feedrow"><span>Early invalidation</span><b>Opposite BOS/CHoCH or structural invalidation → exit alert</b></div>'+
      '<p>Risk per unit: '+fmt(risk)+'. T1 is 1.5R; T2 is 3R. This is a proposed management rule, not a guaranteed outcome.</p>';
  }
  const originalRun=window.runMayankAnalysis;
  if(typeof originalRun==='function'&&!originalRun.__partialTrailWrapped){
    const wrapped=async function(){const result=await originalRun.apply(this,arguments);render();return result;};
    wrapped.__partialTrailWrapped=true;window.runMayankAnalysis=wrapped;
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',render);else render();
  setInterval(render,3000);
})();