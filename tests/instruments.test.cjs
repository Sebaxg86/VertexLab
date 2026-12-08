const test = require('node:test');
const assert = require('node:assert/strict');
const {values,duration,rpmReference,revLights} = require('../public/instruments.js');
test('old recordings do not acquire invented instrument values', () => {
  const v = values({speed:120,throttle:80});
  assert.equal(v.steer,null); assert.equal(v.total,null);
  assert.deepEqual(v.tires,Array.from({length:4},()=>({temp:null,slip:null})));
});
test('converts body accelerations to signed G and steering to input', () => {
  const v = values({steer:-127,accelX:9.80665,accelZ:-9.80665});
  assert.equal(v.steer,-1); assert.equal(v.lateral,1); assert.equal(v.longitudinal,-1);
  assert.ok(Math.abs(v.total-Math.SQRT2)<1e-12);
});
test('zero is a real measurement and slip is magnitude, not grip percentage', () => {
  const v=values({steer:0,accelX:0,accelZ:0,tireTempsC:[0,80,100,120],tireSlipCombined:[0,-1.2,.3,.4]});
  assert.equal(v.steer,0); assert.equal(v.total,0);
  assert.equal(v.tires[0].temp,0); assert.equal(v.tires[1].slip,1.2);
});
test('times switch units at sixty seconds with three decimals',()=>{
  assert.deepEqual(duration(45.1234),{text:'45.123',unit:'s'});
  assert.deepEqual(duration(60),{text:'1.000',unit:'min'});
  assert.deepEqual(duration(90),{text:'1.500',unit:'min'});
});
test('RPM lights prefer the motor limit and explicitly fall back to a measured peak',()=>{
  assert.deepEqual(rpmReference({rpm:4000,engineMaxRpm:8000},6000),{maximum:8000,engine:true,ratio:.5});
  assert.deepEqual(rpmReference({rpm:4000},6000),{maximum:6000,engine:false,ratio:2/3});
  assert.equal(rpmReference({},0).ratio,null);
});
test('RPM lights fill symmetrically from edges toward the center',()=>{
  const half=revLights(.4,3,100);
  assert.deepEqual(half.lit,[true,true,true,true,false,false,false,false,false,false,false,false,true,true,true,true]);
  assert.equal(half.shift,false);
});
test('estimated shift cue lights every bar near the RPM reference, while moving forward',()=>{
  assert.equal(revLights(.96,3,100).shift,true);
  assert.ok(revLights(.96,3,100).lit.every(Boolean));
  assert.equal(revLights(.96,0,100).shift,false);
  assert.equal(revLights(1,1,0).shift,false);
  assert.ok(revLights(null,3,100).lit.every(value=>!value));
});
test('GR86 recorded full-throttle RPM reaches blue before the reported engine maximum',()=>{const {ratio}=rpmReference({rpm:8250,engineMaxRpm:9000},8816);const lights=revLights(ratio,3,150);assert.equal(lights.shift,true);assert.ok(lights.lit.every(Boolean));assert.equal(revLights(7800/9000,3,150).shift,false);});
test('shift cue hysteresis tolerates limiter oscillations and releases after RPM drop',()=>{assert.equal(revLights(.88,3,150).shift,true);assert.equal(revLights(.87,3,150).shift,false);assert.equal(revLights(.87,3,150,true).shift,true);assert.equal(revLights(.859,3,150,true).shift,false);assert.equal(revLights(null,3,150,true).shift,false);assert.equal(revLights(.91,0,150,true).shift,false);});

test('red has a usable range before blue and each pair fades progressively',()=>{assert.equal(revLights(.79,3,100).shift,false);assert.ok(revLights(.79,3,100).levels[7]>.8);assert.ok(revLights(.8,3,100).levels.every(v=>v===1));assert.equal(revLights(.879,3,100).shift,false);assert.equal(revLights(.88,3,100).shift,true);assert.ok(revLights(.025,3,100).levels[0]<revLights(.075,3,100).levels[0]);});

test('gear changes restart a fast RPM light sweep in either direction',()=>{const {revSweep}=require('../public/instruments.js');let state=revSweep(null,{context:'live:1',gear:3,ratio:.9,animate:true},0);assert.equal(state.ratio,.9);state=revSweep(state,{context:'live:1',gear:4,ratio:.6,animate:true},100);assert.equal(state.ratio,0);assert.equal(state.active,true);state=revSweep(state,{context:'live:1',gear:4,ratio:.65,animate:true},210);assert.ok(state.ratio>0&&state.ratio<.65);state=revSweep(state,{context:'live:1',gear:4,ratio:.7,animate:true},320);assert.equal(state.ratio,.7);assert.equal(state.active,false);state=revSweep(state,{context:'live:1',gear:3,ratio:.8,animate:true},400);assert.equal(state.ratio,0);assert.equal(state.active,true);});
test('seeking paused analysis, reconnecting or changing cars never creates fake shift sweeps',()=>{const {revSweep}=require('../public/instruments.js');const initial=revSweep(null,{context:'session:false',gear:3,ratio:.6,animate:false},0);assert.equal(revSweep(initial,{context:'session:false',gear:5,ratio:.8,animate:false},50).ratio,.8);assert.equal(revSweep(initial,{context:'new-car',gear:5,ratio:.8,animate:true},50).active,false);const missing=revSweep(initial,{context:'session:false',gear:null,ratio:null,animate:true},50);assert.equal(missing.active,false);assert.equal(missing.ratio,null);});
test('G-meter point follows inertia convention: right turn left, braking up, acceleration down',()=>{
  const {gPointOffset}=require('../public/instruments.js');
  const rightTurn=gPointOffset(1.5,0,55);
  assert.ok(rightTurn.x<0&&Math.abs(rightTurn.y)<1e-9);
  const leftTurn=gPointOffset(-1.5,0,55);
  assert.ok(leftTurn.x>0);
  const braking=gPointOffset(0,-1.5,55);
  assert.ok(braking.y<0&&Math.abs(braking.x)<1e-9);
  const accelerating=gPointOffset(0,1.0,55);
  assert.ok(accelerating.y>0);
});

test('iRacing real shift-light window stays off below firstRpm and blinks blue only at blinkRpm',()=>{
  const {shiftProgress,revLights}=require('../public/instruments.js');
  const curve={firstRpm:6130,shiftRpm:6690,lastRpm:6800,blinkRpm:7210,redlineRpm:7500};
  const lowPct=shiftProgress({rpm:5800},curve);
  assert.equal(lowPct,0);
  const lowLights=revLights(5800/7500,4,150,false,false,lowPct);
  assert.equal(lowLights.shift,false);
  assert.ok(lowLights.lit.every(v=>!v));
  const midPct=shiftProgress({rpm:6670,shiftIndicatorPct:0.495},curve);
  const midLights=revLights(6670/7500,4,170,false,false,midPct);
  assert.equal(midLights.shift,false);
  assert.equal(midLights.lit.filter(Boolean).length,8);
  const blinkLights=revLights(7210/7500,4,190,false,false,1.0);
  assert.equal(blinkLights.shift,true);
  assert.ok(blinkLights.lit.every(Boolean));
  assert.equal(revLights(7180/7500,4,190,true,false,0.97).shift,true);
  assert.equal(revLights(7100/7500,4,190,true,false,0.90).shift,false);
});

test('steeringDegrees converts iRacing radians to real degrees and falls back cleanly for FH6',()=>{
  const {steeringDegrees,formatSteeringDegrees}=require('../public/instruments.js');
  const left=steeringDegrees({steeringWheelAngle:Math.PI/2,steer:-20});
  assert.equal(left.exact,true);
  assert.ok(Math.abs(left.degrees-(-90))<1e-9);
  assert.equal(formatSteeringDegrees(left.degrees),'Izq. 90°');

  const right=steeringDegrees({steeringWheelAngle:-Math.PI/4});
  assert.equal(right.exact,true);
  assert.ok(Math.abs(right.degrees-45)<1e-9);
  assert.equal(formatSteeringDegrees(right.degrees),'Der. 45°');

  const center=steeringDegrees({steeringWheelAngle:0.002});
  assert.equal(formatSteeringDegrees(center.degrees),'0°');

  const fh6=steeringDegrees({steer:-127});
  assert.equal(fh6.exact,false);
  assert.equal(fh6.degrees,-135);
  assert.equal(formatSteeringDegrees(fh6.degrees),'Izq. 135°');

  const missing=steeringDegrees({});
  assert.equal(missing.degrees,null);
  assert.equal(formatSteeringDegrees(missing.degrees),'Sin datos');
});

test('inputTraceWindow slices the trailing time window with a continuous leading anchor',()=>{
  const {inputTraceWindow}=require('../public/instruments.js');
  const rows=Array.from({length:21},(_,i)=>({t:i*0.5,throttle:i*5,brake:0}));
  const win=inputTraceWindow(rows,'t',8.25,6);
  assert.equal(win.start,2.25);
  assert.equal(win.end,8.25);
  // Leading anchor at t=2.0 (0.25s before start) through t=8.0
  assert.equal(win.points[0].t,2.0);
  assert.equal(win.points.at(-1).t,8.0);

  // Do not pull leading anchor across a breakBefore boundary
  const broken=rows.map(r=>r.t===2.5?{...r,breakBefore:true}:r);
  const winBroken=inputTraceWindow(broken,'t',8.25,6);
  assert.equal(winBroken.points[0].t,2.5);

  // Empty and non-finite inputs stay safe
  assert.deepEqual(inputTraceWindow([],'t',5,6).points,[]);
  assert.deepEqual(inputTraceWindow(rows,'t',NaN,6).points,[]);
});

test('collapsed iRacing shift curves (e.g. BMW M2 G87) delay blue blink closer to redline without altering GR86',()=>{
  const {effectiveShiftRange,shiftProgress,revLights}=require('../public/instruments.js');
  // GR86 has distinct blinkRpm > lastRpm -> untouched
  const gr86={firstRpm:6130,shiftRpm:6690,lastRpm:6800,blinkRpm:7210,redlineRpm:7500};
  assert.equal(effectiveShiftRange(gr86).adjusted,false);
  assert.equal(effectiveShiftRange(gr86).blinkRpm,7210);
  assert.equal(shiftProgress({rpm:7210,shiftIndicatorPct:1},gr86),1);

  // BMW M2 collapses shift == last == blink == 6600 below redline 7000
  const bmw={firstRpm:6000,shiftRpm:6600,lastRpm:6600,blinkRpm:6600,redlineRpm:7000};
  const range=effectiveShiftRange(bmw);
  assert.equal(range.adjusted,true);
  assert.equal(range.blinkRpm,6860);
  // At 6600 and 6800 RPM (even though iRacing reports ShiftIndicatorPct=1.0), stay in solid LEDs
  const at6600=shiftProgress({rpm:6600,shiftIndicatorPct:1},bmw);
  assert.ok(at6600>0.65 && at6600<0.75);
  assert.equal(revLights(6600/7000,4,135,false,false,at6600).shift,false);
  const at6800=shiftProgress({rpm:6800,shiftIndicatorPct:1},bmw);
  assert.ok(at6800>0.90 && at6800<0.96);
  assert.equal(revLights(6800/7000,4,138,false,false,at6800).shift,false);
  // At 6900 RPM (matching in-car dash shift flash), blink blue
  const at6900=shiftProgress({rpm:6900,shiftIndicatorPct:1},bmw);
  assert.equal(at6900,1);
  assert.equal(revLights(6900/7000,4,140,false,false,at6900).shift,true);
});

test('ABS helpers highlight yellow normally, switch to high-contrast cyan on amber/yellow traces, and preserve flagged points in chart reduction',()=>{
  const {isAbsActive,absHighlightColor}=require('../public/instruments.js');
  const {reduce}=require('../public/render-model.js');
  assert.equal(isAbsActive({absActive:true,brake:75}),true);
  assert.equal(isAbsActive({absActive:true,brake:0}),false);
  assert.equal(isAbsActive({absActive:false,brake:90}),false);
  assert.equal(absHighlightColor('#ff414c'),'#ffd84d');
  assert.equal(absHighlightColor('#b8c4d2'),'#ffd84d');
  assert.equal(absHighlightColor('#69baff'),'#ffd84d');
  assert.equal(absHighlightColor('#bc91ff'),'#ffd84d');
  // Amber/yellow lap color (#ffb65b) gets high-contrast cyan instead of yellow
  assert.equal(absHighlightColor('#ffb65b'),'#2de8ff');
  assert.equal(absHighlightColor('#ffd84d'),'#2de8ff');

  // Chart downsampling preserves an ABS-active interior point inside a pixel bucket
  const bucketRows=[
    {t:0.0,brake:20,absActive:false},
    {t:0.1,brake:90,absActive:false},
    {t:0.2,brake:82,absActive:true},
    {t:0.3,brake:30,absActive:false},
  ];
  const reduced=reduce(bucketRows,'t','brake',0,10,10,'absActive');
  assert.ok(reduced.some(r=>r.absActive===true&&r.brake===82));
});
