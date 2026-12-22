(function(root){
  function roundMs(seconds){return Number.isFinite(seconds)&&seconds>0?Math.floor(seconds*1000+0.5):0;}
  function clock(seconds){const ms=roundMs(seconds);return `${Math.floor(ms/60000)}:${String(Math.floor(ms/1000)%60).padStart(2,'0')}.${String(ms%1000).padStart(3,'0')}`;}
  function bounds(lap){return {start:lap?.rows[0]?.t||0,end:lap?.rows.at(-1)?.t||0};}
  function sessionRows(laps){let offset=0;return laps.flatMap(lap=>{const rows=lap.rows.map(row=>({source:row,t:row.t,speed:row.speed,rpm:row.rpm,throttle:row.throttle,brake:row.brake,clutch:row.clutch,absActive:row.absActive,lapTime:row.lapTime,raceTime:row.raceTime,gap:row.gap,breakBefore:row.breakBefore,lapId:lap.id,lapDistance:row.d,d:offset+row.d}));offset+=lap.rows.at(-1)?.d||0;return rows;});}
  function instrumentSample(sample){return sample?.source?{...sample.source,t:sample.t,d:sample.d,lapId:sample.lapId,lapDistance:sample.lapDistance}:sample;}
  function atDistance(lap,distance){
    const rows=lap?.rows||[];
    if(!rows.length||distance<rows[0].d||distance>rows.at(-1).d)return null;
    let lo=0,hi=rows.length-1;
    while(lo<hi){const m=(lo+hi)>>1;if(rows[m].d<distance)lo=m+1;else hi=m;}
    const b=rows[lo],a=rows[Math.max(0,lo-1)];
    if(b.d===distance)return b.t;
    if(b.gap||b.breakBefore)return null;
    return a.t+(b.t-a.t)*(distance-a.d)/(b.d-a.d||1);
  }
  function lapStart(lap){const first=lap?.rows[0];return bounds(lap).start-(Number.isFinite(first?.lapTime)&&first.lapTime>=0?first.lapTime:0);}
  function atElapsed(lap,elapsed){const b=bounds(lap),time=lapStart(lap)+elapsed;return elapsed<0||!lap?.rows.length||time<b.start||time>b.end?null:time;}
  const comparisonCache=new WeakMap();
  function comparisonSeries(laps){return laps.map(lap=>{if(!comparisonCache.has(lap)){const start=lapStart(lap);comparisonCache.set(lap,{id:lap.id,rows:lap.rows.map(row=>({...row,elapsed:row.t-start}))});}return comparisonCache.get(lap);});}
  function videoChoices(selected,previous){const ids=[...selected];const kept=previous.filter(id=>ids.includes(id));return [...new Set([...kept,...ids])].slice(0,2);}
  function sampleAtTime(rows,time){
    if(!Number.isFinite(time)||!rows.length||time<rows[0].t||time>rows.at(-1).t)return null;
    let lo=0,hi=rows.length;
    while(lo<hi){const m=(lo+hi)>>1;if(rows[m].t<=time)lo=m+1;else hi=m;}
    const a=rows[Math.max(0,lo-1)],b=rows[Math.min(lo,rows.length-1)];
    // Resume shares the last active timestamp: use the new segment's reading,
    // matching the OBS timeline's newest-anchor selection.
    if(a.t===time)return a;
    if(b.gap||b.breakBefore)return null;
    const sample=time-a.t<b.t-time?a:b;
    // Only distance is interpolated for smooth comparison clocks; readings stay measured.
    return {...sample,t:time,d:a.d+(b.d-a.d)*(time-a.t)/(b.t-a.t||1)};
  }
  // The audible video is the playback clock. Buffering freezes telemetry, never triggers catch-up seeks.
  function videoClock(state,timeline){
    const {current,meta,allMode,sourceLap,referenceLap,video}=state;
    if(video.error||video.ended||!Number.isFinite(video.duration))return null;
    let sourceTime=current;
    if(!allMode)sourceTime=atElapsed(sourceLap,current-lapStart(referenceLap));
    const target=sourceTime===null?null:timeline.toVideo(meta,sourceTime);
    if(target===null||target<0||target>video.duration)return null;
    if(video.seeking||video.readyState<2)return current;
    const measured=timeline.fromVideo(meta,Number.isFinite(video.presentedTime)?video.presentedTime:video.currentTime);
    if(!Number.isFinite(measured))return null;
    if(allMode||sourceLap?.id===referenceLap?.id)return measured;
    return lapStart(referenceLap)+measured-lapStart(sourceLap);
  }
  function observedDuration(lap){
    const rows=lap?.rows||[];
    let total=0,prevT=null;
    for(const row of rows){
      const t=row?.t;
      if(!Number.isFinite(t)){prevT=null;continue;}
      if(prevT!==null&&!row.gap&&!row.breakBefore){
        const dt=t-prevT;
        if(dt>0)total+=dt;
      }
      prevT=t;
    }
    return total;
  }
  function lapTimeValue(lap){
    if(Number.isFinite(lap?.serverMilliseconds)&&lap.serverMilliseconds>0)return lap.serverMilliseconds/1000;
    if(Number.isFinite(lap?.officialTime)&&lap.officialTime>0)return lap.officialTime;
    if(lap?.partial||lap?.rows?.[0]?.sim==='iracing'||lap?.timingSource==='estimated'||lap?.timing_source==='estimated'){
      const obs=observedDuration(lap);
      if(obs>0)return obs;
    }
    return (lap?.rows||[]).reduce((max,row)=>Math.max(max,Number.isFinite(row.lapTime)?row.lapTime:0),0);
  }
  function lapTimeMs(lap){
    if(Number.isFinite(lap?.serverMilliseconds)&&lap.serverMilliseconds>0)return Math.round(lap.serverMilliseconds);
    return roundMs(lapTimeValue(lap));
  }
  function isCompetitiveLap(lap,timeOverride){
    if(!lap||lap.outlap||lap.partial||lap.invalid||lap.serverUnverified===true)return false;
    if(lap.recordEligible===false||lap.record_eligible===false)return false;
    const ms=timeOverride!==undefined?roundMs(timeOverride):lapTimeMs(lap);
    return ms>0;
  }
  function fastestLapIds(laps){
    const complete=laps.filter(lap=>lap?.rows?.length>1&&isCompetitiveLap(lap)).map(lap=>({id:lap.id,ms:lapTimeMs(lap)})).filter(lap=>lap.ms>0);
    if(!complete.length)return [];
    const bestMs=Math.min(...complete.map(lap=>lap.ms));
    return complete.filter(lap=>lap.ms===bestMs).map(lap=>lap.id);
  }
  function lapSummary(laps){
    const rows=laps.filter(lap=>lap?.rows?.length).map(lap=>{
      const time=lapTimeValue(lap);
      const timeMs=lapTimeMs(lap);
      const recordEligible=isCompetitiveLap(lap)&&timeMs>0;
      return {id:lap.id,number:lap.number,partial:!!lap.partial,outlap:!!lap.outlap,invalid:!!lap.invalid,serverUnverified:lap.serverUnverified===true,recordEligible,invalidReason:lap.invalidReason??lap.invalid_reason??null,timingSource:lap.timingSource??lap.timing_source??null,time,timeMs};
    });
    const eligibleMs=rows.filter(row=>row.recordEligible&&row.timeMs>0).map(row=>row.timeMs);
    const bestMs=eligibleMs.length?Math.min(...eligibleMs):null;
    return rows.map(row=>{
      const isBest=bestMs!==null&&row.recordEligible&&row.timeMs===bestMs;
      const deltaMs=bestMs!==null&&row.recordEligible&&row.timeMs>0?Math.max(0,row.timeMs-bestMs):null;
      return {...row,best:isBest,deltaMs,delta:deltaMs!==null?deltaMs/1000:null};
    });
  }
  const timeSeriesCache=new WeakMap();
  function timeSeries(rows){
    if(timeSeriesCache.has(rows))return timeSeriesCache.get(rows);
    const series=[];let previous=null;
    for(const row of rows){let item=series.at(-1);if(!item||item.id!==row.lapId){item={id:row.lapId,rows:previous&&!row.gap&&!row.breakBefore?[previous]:[]};series.push(item);}item.rows.push(row);previous=row;}
    timeSeriesCache.set(rows,series);return series;
  }
  function lapTimeline(laps,total){return laps.filter(lap=>lap.rows.length).map(lap=>{const b=bounds(lap);return {id:lap.id,number:lap.number,partial:!!lap.partial,start:Math.max(0,b.start),end:Math.min(total,b.end)};}).filter(lap=>lap.end>lap.start);}
  root.RaceAnalysis={clock,roundMs,bounds,sessionRows,instrumentSample,atDistance,lapStart,atElapsed,comparisonSeries,videoChoices,sampleAtTime,videoClock,observedDuration,lapTimeValue,lapTimeMs,isCompetitiveLap,fastestLapIds,lapSummary,timeSeries,lapTimeline};
  if(typeof module!=='undefined')module.exports=root.RaceAnalysis;
})(globalThis);
