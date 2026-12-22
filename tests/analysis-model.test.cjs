const test=require('node:test');
const assert=require('node:assert/strict');
const {clock,bounds,sessionRows,atDistance,videoChoices}=require('../public/analysis-model.js');
const laps=[{id:0,rows:[{t:0,d:0},{t:10,d:100}]},{id:1,rows:[{t:10.02,d:0},{t:22,d:100}]}];
test('whole session retains session time and accumulates distance without changing saved rows',()=>{const rows=sessionRows(laps);assert.deepEqual(rows.map(r=>r.t),[0,10,10.02,22]);assert.deepEqual(rows.map(r=>r.d),[0,100,100,200]);assert.equal(rows[3].lapDistance,100);assert.equal(laps[1].rows[0].d,0);});
test('lap bounds constrain playback to recorded portion',()=>{assert.deepEqual(bounds(laps[1]),{start:10.02,end:22});assert.deepEqual(bounds(undefined),{start:0,end:0});});
test('comparison maps equal distance to different session video times',()=>{assert.equal(atDistance(laps[0],50),5);assert.equal(atDistance(laps[1],50),16.009999999999998);assert.equal(atDistance(laps[1],-1),null);assert.equal(atDistance(laps[1],101),null);});
test('comparison never interpolates missing coverage',()=>{assert.equal(atDistance({rows:[{t:0,d:0},{t:10,d:100,breakBefore:true}]},50),null);assert.equal(atDistance({rows:[{t:0,d:0},{t:10,d:100,gap:true}]},50),null);});
test('fifteen comparisons retain at most two stable valid video choices',()=>{const selected=new Set(Array.from({length:15},(_,i)=>i));assert.deepEqual(videoChoices(selected,[7,12]),[7,12]);selected.delete(7);assert.deepEqual(videoChoices(selected,[7,12]),[12,0]);assert.deepEqual(videoChoices(new Set([3]),[7,12]),[3]);});
test('lap clock handles millisecond rollover',()=>{assert.equal(clock(59.9996),'1:00.000');assert.equal(clock(106.589),'1:46.589');});
const {sampleAtTime}=require('../public/analysis-model.js');
test('smooth distance clocks keep measured readings and refuse telemetry gaps',()=>{const rows=[{t:10,d:0,speed:20},{t:12,d:100,speed:80}];const sample=sampleAtTime(rows,10.5);assert.equal(sample.d,25);assert.equal(sample.t,10.5);assert.equal(sample.speed,20);assert.equal(sampleAtTime(rows,9),null);assert.equal(sampleAtTime([{t:0,d:0},{t:1,d:10,gap:true}],.5),null);});
test('resume timestamp uses the newest sample, matching the newest OBS anchor',()=>{const rows=[{t:0,d:0,steer:0},{t:1,d:10,steer:-127},{t:1,d:10,steer:127,breakBefore:true},{t:2,d:20,steer:60}];assert.equal(sampleAtTime(rows,1).steer,127);assert.equal(sampleAtTime(rows,1.1).steer,127);assert.equal(sampleAtTime(rows,0).steer,0);assert.equal(sampleAtTime(rows,2).steer,60);});
const {fastestLapIds}=require('../public/analysis-model.js');
test('fastest lap excludes partial laps even if their recorded duration is shorter',()=>{const lap=(id,time,partial=false)=>({id,partial,rows:[{lapTime:0},{lapTime:time}]});assert.deepEqual(fastestLapIds([lap(0,12,true),lap(1,81),lap(2,78),lap(3,20,true)]),[2]);assert.deepEqual(fastestLapIds([lap(0,12,true)]),[]);assert.deepEqual(fastestLapIds([]),[]);});
test('equal complete lap times both receive the fastest distinction',()=>{const rows=[{lapTime:0},{lapTime:80.123}];assert.deepEqual(fastestLapIds([{id:1,rows},{id:2,rows}]),[1,2]);});

test('informational lap summaries compare complete laps to best and label partial coverage',()=>{const {lapSummary}=require('../public/analysis-model.js');const laps=[{id:0,number:0,partial:true,rows:[{t:0,lapTime:10},{t:12,lapTime:22}]},{id:1,number:1,partial:false,rows:[{t:12,lapTime:0},{t:72,lapTime:60}]},{id:2,number:2,partial:false,rows:[{t:72,lapTime:0},{t:134.5,lapTime:62.5}]}];const result=lapSummary(laps);assert.equal(result[0].delta,null);assert.equal(result[0].time,12);assert.equal(result[1].best,true);assert.equal(result[2].delta,2.5);assert.equal(result[2].best,false);assert.deepEqual(lapSummary([]),[]);});

test('whole-session colour series retain lap identity, boundary continuity and cached geometry',()=>{const {timeSeries}=require('../public/analysis-model.js');const rows=[{t:0,lapId:0,d:0},{t:1,lapId:0,d:10},{t:2,lapId:2,d:20},{t:3,lapId:2,d:30},{t:4,lapId:5,d:40,gap:true}];const series=timeSeries(rows);assert.deepEqual(series.map(s=>s.id),[0,2,5]);assert.equal(series[1].rows[0],rows[1]);assert.equal(series[1].rows[1],rows[2]);assert.deepEqual(series[2].rows,[rows[4]]);assert.equal(timeSeries(rows),series);assert.equal(rows.length,5);});
test('transport colour segments use actual session time and retain unrecorded gaps',()=>{const {lapTimeline}=require('../public/analysis-model.js');const segments=lapTimeline([{id:2,number:2,partial:false,rows:[{t:10},{t:50}]},{id:5,number:5,partial:true,rows:[{t:55},{t:80}]}],75);assert.deepEqual(segments,[{id:2,number:2,partial:false,start:10,end:50},{id:5,number:5,partial:true,start:55,end:75}]);assert.deepEqual(lapTimeline([],0),[]);});

test('session overview shares heavy telemetry arrays while preserving instrument readings',()=>{
 const model=require('../public/analysis-model.js'),temps=[80,81,82,83],slip=[.1,.2,.3,.4];
 const original={t:0,d:0,rpm:6000,speed:100,throttle:80,brake:0,tireTemp:temps,tireSlipRatio:slip,steer:45};
 const rows=model.sessionRows([{id:0,rows:[original,{...original,t:1,d:100}]}]);
 assert.equal(rows[0].source,original);assert.equal(Object.hasOwn(rows[0],'tireTemp'),false);
 const sample=model.instrumentSample(model.sampleAtTime(rows,.5));assert.equal(sample.tireTemp,temps);assert.equal(sample.tireSlipRatio,slip);assert.equal(sample.steer,45);assert.equal(sample.d,50);assert.equal(sample.rpm,6000);
});

test('video clock follows decoded media time instead of accumulating frame timer drift',()=>{
 const {videoClock}=require('../public/analysis-model.js'),timeline=require('../public/timeline.js');
 const state={current:10,meta:{version:1,offset:2},allMode:true,video:{duration:100,currentTime:12.8,readyState:4,seeking:false,ended:false,error:null}};
 assert.ok(Math.abs(videoClock(state,timeline)-10.8)<1e-8);
 // If media stalls, telemetry holds the same instant instead of racing ahead and seeking.
 state.current=10.8;assert.ok(Math.abs(videoClock(state,timeline)-10.8)<1e-8);
 state.video.seeking=true;state.video.currentTime=0;assert.equal(videoClock(state,timeline),10.8);
 state.video.seeking=false;state.video.readyState=1;assert.equal(videoClock(state,timeline),10.8);
});
test('comparison clock maps equal elapsed time despite different speeds and distances',()=>{
 const {videoClock}=require('../public/analysis-model.js'),timeline=require('../public/timeline.js');
 const sourceLap={id:3,rows:[{t:30,d:0},{t:40,d:100}]},referenceLap={id:6,rows:[{t:60,d:0},{t:80,d:100}]};
 const state={current:65,meta:{version:1},allMode:false,sourceLap,referenceLap,video:{duration:100,currentTime:35,readyState:4,seeking:false,ended:false,error:null}};
 assert.equal(videoClock(state,timeline),65);
});
test('video clock preserves OBS pause anchors and allows telemetry-only sections to advance',()=>{
 const {videoClock}=require('../public/analysis-model.js'),timeline=require('../public/timeline.js');
 const state={current:5,meta:{version:2,syncSegments:[{tStart:1,tEnd:10,videoStart:2},{tStart:11,tEnd:20,videoStart:14}]},allMode:true,video:{duration:25,currentTime:7,readyState:4}};
 assert.equal(videoClock(state,timeline),6);
 state.current=10.5;assert.equal(videoClock(state,timeline),null);
 state.current=12;state.video.currentTime=15;assert.equal(videoClock(state,timeline),12);
 state.video.error={code:3};assert.equal(videoClock(state,timeline),null);
});

test('irregular rendering and repeated buffering never accumulate catch-up drift against video',()=>{
 const {videoClock}=require('../public/analysis-model.js'),timeline=require('../public/timeline.js');
 const state={current:0,meta:{version:1},allMode:true,video:{duration:120,currentTime:0,readyState:4,seeking:false,ended:false,error:null}};
 for(let frame=0;frame<1000;frame++){
  const elapsed=frame%7===0?.18:1/60,buffering=frame%100<15;
  if(!buffering)state.video.currentTime+=elapsed;
  state.current=videoClock(state,timeline);
  assert.ok(Math.abs(state.current-state.video.currentTime)<1e-9);
 }
});


test('visible readings use the image PTS even when the media clock is slightly ahead',()=>{
 const {videoClock}=require('../public/analysis-model.js'),timeline=require('../public/timeline.js');
 const state={current:10,meta:{version:1,offset:.058},allMode:true,video:{duration:100,currentTime:10.1,presentedTime:10.066,readyState:4,seeking:false}};
 assert.ok(Math.abs(videoClock(state,timeline)-10.008)<1e-9);
});

test('elapsed comparison retains recorded readings, stops at coverage and caches chart geometry',()=>{
 const {atElapsed,comparisonSeries}=require('../public/analysis-model.js');
 const laps=[{id:1,rows:[{t:50,d:0,speed:80},{t:60,d:100,speed:90}]},{id:2,rows:[{t:100,d:0,speed:70},{t:115,d:110,speed:60}]}];
 assert.equal(atElapsed(laps[0],5),55);assert.equal(atElapsed(laps[1],5),105);
 assert.equal(atElapsed(laps[0],11),null);assert.equal(atElapsed(laps[0],-1),null);
 const series=comparisonSeries(laps);assert.deepEqual(series.map(l=>l.rows.map(r=>r.elapsed)),[[0,10],[0,15]]);
 assert.equal(series[0],comparisonSeries(laps)[0]);assert.equal(laps[0].rows[0].elapsed,undefined);
 assert.equal(series[1].rows[1].speed,60);
});

test('lap origin uses the recorded game lap clock and never invents missing opening samples',()=>{
 const {lapStart,atElapsed,comparisonSeries,sampleAtTime}=require('../public/analysis-model.js');
 const lap={id:0,rows:[{t:100,lapTime:.043,d:0},{t:110,lapTime:10.043,d:80}]};
 assert.equal(lapStart(lap),99.957);assert.equal(atElapsed(lap,0),null);
 assert.ok(Math.abs(atElapsed(lap,5)-104.957)<1e-9);
 assert.ok(Math.abs(comparisonSeries([lap])[0].rows[0].elapsed-.043)<1e-9);
 assert.equal(sampleAtTime(lap.rows,NaN),null);
});

test('officialTime overrides sampled lapTime for iRacing millisecond accuracy and preserves outlap tag',()=>{
 const {lapTimeValue,fastestLapIds,lapSummary}=require('../public/analysis-model.js');
 const laps=[
  {id:0,number:0,partial:true,outlap:true,officialTime:182.080,rows:[{t:0,lapTime:0},{t:188,lapTime:182.094}]},
  {id:1,number:1,partial:false,officialTime:175.885,rows:[{t:188,lapTime:0},{t:363.9,lapTime:175.894}]}
 ];
 assert.equal(lapTimeValue(laps[0]),182.080);
 assert.equal(lapTimeValue(laps[1]),175.885);
 assert.deepEqual(fastestLapIds(laps),[1]);
 const summary=lapSummary(laps);
 assert.equal(summary[0].outlap,true);
 assert.equal(summary[0].time,182.080);
 assert.equal(summary[1].best,true);
 assert.equal(summary[1].time,175.885);
});

test('ineligible laps and rollback fragments never become best or skew deltas (Omar exact case)',()=>{
 const {fastestLapIds,lapSummary,isCompetitiveLap}=require('../public/analysis-model.js');
 const laps=[
  {id:5,number:5,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:127.697,rows:[{t:0,lapTime:0},{t:127.697,lapTime:127.697}]},
  {id:10,number:10,partial:true,outlap:false,invalid:true,recordEligible:false,invalidReason:'lap_rollback',rows:[{t:130,lapTime:0},{t:134.984,lapTime:4.984}]},
  {id:11,number:11,partial:false,outlap:false,invalid:false,recordEligible:false,timingSource:'estimated',officialTime:121.500,rows:[{t:140,lapTime:0},{t:261.5,lapTime:121.500}]},
  {id:12,number:12,partial:false,outlap:false,invalid:false,record_eligible:false,timing_source:'estimated',officialTime:120.000,rows:[{t:270,lapTime:0},{t:390,lapTime:120.000}]},
  {id:14,number:14,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:128.068,rows:[{t:400,lapTime:0},{t:528.068,lapTime:128.068}]},
 ];
 assert.equal(isCompetitiveLap(laps[0]),true);
 assert.equal(isCompetitiveLap(laps[1]),false);
 assert.equal(isCompetitiveLap(laps[2]),false);
 assert.equal(isCompetitiveLap(laps[3]),false);
 assert.deepEqual(fastestLapIds(laps),[5]);
 const summary=lapSummary(laps);
 assert.equal(summary[0].best,true);
 assert.equal(summary[0].delta,0);
 assert.equal(summary[1].best,false);
 assert.equal(summary[1].delta,null);
 assert.equal(summary[2].best,false);
 assert.equal(summary[2].delta,null);
 assert.equal(summary[3].best,false);
 assert.equal(summary[3].delta,null);
 assert.equal(summary[4].best,false);
 assert.ok(Math.abs(summary[4].delta-0.371)<1e-6);
});

test('sessions with zero eligible laps produce empty fastestLapIds and null deltas',()=>{
 const {fastestLapIds,lapSummary}=require('../public/analysis-model.js');
 const laps=[
  {id:0,number:0,partial:false,outlap:false,invalid:false,recordEligible:false,officialTime:130.0,rows:[{t:0,lapTime:0},{t:130,lapTime:130}]},
  {id:1,number:1,partial:false,outlap:false,invalid:false,record_eligible:false,officialTime:128.0,rows:[{t:130,lapTime:0},{t:258,lapTime:128}]},
 ];
 assert.deepEqual(fastestLapIds(laps),[]);
 const summary=lapSummary(laps);
 assert.ok(summary.every(r=>r.best===false&&r.delta===null&&r.recordEligible===false));
});

test('serverUnverified laps cannot become fastest or receive competitive deltas',()=>{
 const {isCompetitiveLap,fastestLapIds,lapSummary}=require('../public/analysis-model.js');
 const laps=[
  {id:0,number:0,partial:false,outlap:false,invalid:false,recordEligible:true,serverUnverified:true,officialTime:131.962,rows:[{t:0,lapTime:0},{t:131.962,lapTime:131.962}]},
  {id:1,number:1,partial:false,outlap:false,invalid:false,recordEligible:true,serverUnverified:true,officialTime:132.615,rows:[{t:131.962,lapTime:0},{t:264.577,lapTime:132.615}]},
 ];
 assert.equal(isCompetitiveLap(laps[0]),false);
 assert.deepEqual(fastestLapIds(laps),[]);
 const summary=lapSummary(laps);
 assert.ok(summary.every(r=>r.best===false&&r.delta===null&&r.serverUnverified===true&&r.recordEligible===false));
});

test('iRacing estimated durations match canonical observed interval and exclude gaps',()=>{
 const {observedDuration,lapTimeValue,lapTimeMs,lapSummary}=require('../public/analysis-model.js');
 const cases=[
  {dur:145.5461,lt:145.5818,expectedMs:145546},
  {dur:137.5160,lt:137.5353,expectedMs:137516},
  {dur:140.0940,lt:140.1063,expectedMs:140094},
  {dur:135.7810,lt:135.8008,expectedMs:135781},
  {dur:141.6710,lt:141.7014,expectedMs:141671},
  {dur:133.3440,lt:133.3793,expectedMs:133344},
 ];
 for(const c of cases){
  const lap={id:1,number:1,partial:false,outlap:false,invalid:false,recordEligible:false,timingSource:'estimated',rows:[{sim:'iracing',t:10,lapTime:0},{sim:'iracing',t:10+c.dur,lapTime:c.lt}]};
  assert.equal(lapTimeMs(lap),c.expectedMs);
 }
 // Canonical serverMilliseconds takes precedence while preserving estimated status
 const srvLap={id:2,number:2,partial:false,outlap:false,invalid:false,recordEligible:false,timingSource:'estimated',serverMilliseconds:145546,rows:[{sim:'iracing',t:0,lapTime:0},{sim:'iracing',t:145.582,lapTime:145.582}]};
 assert.equal(lapTimeValue(srvLap),145.546);
 const s=lapSummary([srvLap])[0];
 assert.equal(s.timingSource,'estimated');
 assert.equal(s.recordEligible,false);
 // Gap inside rows never adds dead time
 const gapped={id:3,number:3,partial:true,rows:[{sim:'iracing',t:0},{sim:'iracing',t:1},{sim:'iracing',t:50,gap:true},{sim:'iracing',t:52}]};
 assert.ok(Math.abs(observedDuration(gapped)-3)<1e-9);
});

test('fastestLapIds and lapSummary compare strictly by rounded integer milliseconds',()=>{
 const {roundMs,fastestLapIds,lapSummary,lapTimeMs}=require('../public/analysis-model.js');
 // Half-ms threshold parity with center_hub._round_ms
 assert.equal(roundMs(125.00045),125000);
 assert.equal(roundMs(125.00049),125000);
 assert.equal(roundMs(125.0005),125001);
 assert.equal(roundMs(125.00055),125001);

 // Exact reported case: 125.00045 vs 125.00055 (125000 vs 125001 ms)
 const a={id:1,number:1,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.00045,rows:[{t:0},{t:125.00045}]};
 const b={id:2,number:2,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.00055,rows:[{t:125.00045},{t:250.001}]};
 assert.equal(lapTimeMs(a),125000);
 assert.equal(lapTimeMs(b),125001);
 assert.deepEqual(fastestLapIds([a,b]),[1]);
 const sumFwd=lapSummary([a,b]);
 assert.equal(sumFwd[0].best,true);
 assert.equal(sumFwd[0].deltaMs,0);
 assert.equal(sumFwd[0].delta,0);
 assert.equal(sumFwd[1].best,false);
 assert.equal(sumFwd[1].deltaMs,1);
 assert.equal(sumFwd[1].delta,0.001);

 // Reverse order
 assert.deepEqual(fastestLapIds([b,a]),[1]);
 const sumRev=lapSummary([b,a]);
 assert.equal(sumRev[0].best,false);
 assert.equal(sumRev[0].deltaMs,1);
 assert.equal(sumRev[1].best,true);
 assert.equal(sumRev[1].deltaMs,0);

 // True tie after rounding (both 125000 ms)
 const t1={id:10,number:10,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.0001,rows:[{t:0},{t:125}]};
 const t2={id:11,number:11,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.0004,rows:[{t:0},{t:125}]};
 assert.deepEqual(fastestLapIds([t1,t2]),[10,11]);
 assert.ok(lapSummary([t1,t2]).every(r=>r.best&&r.deltaMs===0&&r.delta===0));

 // Invalid / zero / negative / NaN / Infinity times excluded
 const bad=[
  {id:20,number:20,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:0,rows:[{t:0},{t:0}]},
  {id:21,number:21,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:-5,rows:[{t:0},{t:0}]},
  {id:22,number:22,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:NaN,rows:[{t:0},{t:0}]},
  {id:23,number:23,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:Infinity,rows:[{t:0},{t:0}]},
 ];
 assert.deepEqual(fastestLapIds(bad),[]);
 assert.ok(lapSummary(bad).every(r=>!r.best&&r.delta===null&&r.deltaMs===null&&!r.recordEligible));

 // serverMilliseconds takes priority over local float
 const srvFast={id:30,number:30,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.002,serverMilliseconds:125000,rows:[{t:0},{t:125.002}]};
 const srvSlow={id:31,number:31,partial:false,outlap:false,invalid:false,recordEligible:true,officialTime:125.0001,serverMilliseconds:125001,rows:[{t:0},{t:125.0001}]};
 assert.deepEqual(fastestLapIds([srvFast,srvSlow]),[30]);
 assert.equal(lapSummary([srvFast,srvSlow])[1].deltaMs,1);
});
