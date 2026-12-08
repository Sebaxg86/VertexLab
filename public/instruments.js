/* Instantaneous values only: no inferred grip percentages or historical backfill. */
(function(root) {
  const finite = Number.isFinite;
  function values(sample) {
    const steer = finite(sample?.steer) ? Math.max(-1, Math.min(1, sample.steer/127)) : null;
    const lateral = finite(sample?.accelX) ? sample.accelX/9.80665 : null;
    const longitudinal = finite(sample?.accelZ) ? sample.accelZ/9.80665 : null;
    return {steer, lateral, longitudinal,
      total: lateral !== null && longitudinal !== null ? Math.hypot(lateral,longitudinal) : null,
      tires: [0,1,2,3].map(i => ({
        temp: finite(sample?.tireTempsC?.[i]) ? sample.tireTempsC[i] : null,
        slip: finite(sample?.tireSlipCombined?.[i]) ? Math.abs(sample.tireSlipCombined[i]) : null
      }))};
  }
  function duration(seconds) {
    if (!finite(seconds)) return {text:'—',unit:'s'};
    return seconds<60 ? {text:seconds.toFixed(3),unit:'s'} : {text:(seconds/60).toFixed(3),unit:'min'};
  }
  function rpmReference(sample, observedPeak) {
    const engine = finite(sample?.engineMaxRpm) && sample.engineMaxRpm>0;
    const maximum = engine ? sample.engineMaxRpm : finite(observedPeak) && observedPeak>0 ? observedPeak : null;
    return {maximum,engine,ratio:maximum && finite(sample?.rpm) ? Math.max(0,Math.min(1,sample.rpm/maximum)) : null};
  }
  function effectiveShiftRange(shiftLights) {
    if (!shiftLights) return null;
    const first = shiftLights.firstRpm, last = shiftLights.lastRpm, blink = shiftLights.blinkRpm, redline = shiftLights.redlineRpm;
    if (!finite(first) || !finite(blink) || blink <= first) return null;
    // Some iRacing cars (e.g. BMW M2 G87) collapse SLShiftRPM == SLLastRPM == SLBlinkRPM well
    // below DriverCarRedLine, making ShiftIndicatorPct hit 1.0 hundreds of RPM before the in-car
    // dash actually flashes. When blink has no distinct stage above lastRpm and redline is higher,
    // place the blink point 65% of the way from lastRpm toward redline (capped at 98.5% redline).
    const collapsed = finite(last) && blink <= last && finite(redline) && redline > blink + 50;
    const effectiveBlink = collapsed
      ? Math.max(blink, Math.min(redline * 0.985, last + (redline - last) * 0.65))
      : blink;
    return {firstRpm: first, blinkRpm: effectiveBlink, adjusted: collapsed};
  }
  function shiftProgress(sample, shiftLights=null) {
    const range = effectiveShiftRange(shiftLights);
    if (range?.adjusted && finite(sample?.rpm)) {
      return Math.max(0, Math.min(1, (sample.rpm - range.firstRpm) / (range.blinkRpm - range.firstRpm)));
    }
    if (finite(sample?.shiftIndicatorPct)) return Math.max(0, Math.min(1, sample.shiftIndicatorPct));
    if (range && finite(sample?.rpm)) {
      return Math.max(0, Math.min(1, (sample.rpm - range.firstRpm) / (range.blinkRpm - range.firstRpm)));
    }
    return null;
  }
  function isAbsActive(sample) {
    return Boolean(sample?.absActive) && (!finite(sample?.brake) || sample.brake > 1);
  }
  function absHighlightColor(baseColor) {
    if (typeof baseColor === 'string') {
      const match = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(baseColor.trim());
      if (match) {
        const r = parseInt(match[1], 16), g = parseInt(match[2], 16), b = parseInt(match[3], 16);
        if (r >= 180 && g >= 130 && b <= 140) return '#2de8ff';
      }
    }
    return '#ffd84d';
  }
  function revLights(ratio, gear, speed, wasShifting=false, live=false, shiftPct=null) {
    if (finite(shiftPct)) {
      const pct = Math.max(0, Math.min(1, shiftPct));
      // Real shift-light window (e.g. iRacing ShiftIndicatorPct 0..1):
      // off below firstRpm, fills symmetrically green->amber->red across 0..0.99,
      // and flashes blue at blinkRpm (>=0.99, releasing below 0.96).
      const shift = pct >= (wasShifting ? .96 : .99) && gear > 0 && speed > 15;
      const levels = Array.from({length:16}, (_, i) => {
        if (shift) return 1;
        if (pct <= 0) return 0;
        const pair = Math.min(i, 15 - i);
        const progress = (pct / .99) * 8;
        return Math.max(0, Math.min(1, progress - pair));
      });
      return {shift, levels, lit: levels.map(level => level > 0)};
    }
    const valid = finite(ratio);
    // The reported engine maximum can exceed the full-throttle limiter.
    // Enter at 88%; release below 86% to avoid flickering around the threshold.
    const shift = valid && ratio>=(wasShifting ? .86 : .88) && gear>0 && speed>15;
    const levels=Array.from({length:16},(_,i)=>{
      if (!valid || shift) return shift ? 1 : 0;
      const pair=Math.min(i,15-i);
      // In LIVE, reserve the red pairs for the final stretch before blue.
      const progress=live && pair>=6 ? 6+(ratio-.79)/.045 : ratio/.8*8;
      return Math.max(0,Math.min(1,progress-pair));
    });
    return {shift,levels,lit:levels.map(level=>level>0)};
  }
  function revSweep(previous,reading,now){
    const {context,gear,ratio,animate}=reading;
    const valid=finite(gear)&&finite(ratio);
    const same=previous?.context===context;
    let started=same?previous.started:null;
    if(!animate||!valid)started=null;
    else if(same&&finite(previous.gear)&&previous.gear!==gear)started=now;
    const elapsed=started===null?220:Math.max(0,now-started),active=!!animate&&valid&&elapsed<220;
    const progress=active?1-Math.pow(1-elapsed/220,3):1;
    return {context,gear:valid?gear:null,started:active?started:null,active,ratio:valid?ratio*progress:ratio};
  }
  function gearDisplay(previous, context, gear, now) {
    if (previous?.context !== context || !finite(gear) || gear !== 11 || !finite(previous.gear) || previous.gear === 11) {
      return {context, gear, pendingSince: null};
    }
    // Hold a brief 11 during a shift but still display a sustained reading.
    const pendingSince = previous.pendingSince ?? now;
    return now - pendingSince < 120
      ? {context, gear: previous.gear, pendingSince}
      : {context, gear, pendingSince: null};
  }
  function steeringDegrees(sample) {
    if (finite(sample?.steeringWheelAngle)) {
      const degrees = -sample.steeringWheelAngle * (180 / Math.PI);
      return {degrees: degrees === 0 ? 0 : degrees, exact: true};
    }
    if (finite(sample?.steer)) {
      const degrees = Math.max(-1, Math.min(1, sample.steer / 127)) * 135;
      return {degrees: degrees === 0 ? 0 : degrees, exact: false};
    }
    return {degrees: null, exact: false};
  }
  function formatSteeringDegrees(degrees) {
    if (!finite(degrees)) return 'Sin datos';
    const rounded = Math.round(degrees);
    if (rounded === 0) return '0°';
    return `${rounded < 0 ? 'Izq.' : 'Der.'} ${Math.abs(rounded)}°`;
  }
  function inputTraceWindow(rows, timeKey, endTime, span=6) {
    const windowSpan = finite(span) && span > 0 ? span : 6;
    if (!Array.isArray(rows) || !rows.length || !finite(endTime)) {
      return {start: 0, end: windowSpan, points: []};
    }
    const start = endTime - windowSpan;
    // Find first index with t >= start
    let lo = 0, hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      const v = rows[mid]?.[timeKey];
      if (!finite(v) || v < start) lo = mid + 1; else hi = mid;
    }
    let from = lo;
    // Include one leading anchor point right before the window start for smooth edge entry.
    if (from > 0) {
      const prev = rows[from - 1], cur = rows[from];
      const pt = prev?.[timeKey];
      if (finite(pt) && start - pt <= 1.0 && !cur?.gap && !cur?.breakBefore) from -= 1;
    }
    // Find last index with t <= endTime
    lo = from; hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      const v = rows[mid]?.[timeKey];
      if (finite(v) && v <= endTime) lo = mid + 1; else hi = mid;
    }
    return {start, end: endTime, points: rows.slice(from, lo)};
  }
  function gPointOffset(lateral, longitudinal, radius=55) {
    // Inertia ("ball") convention used by Forza HUD, F1 TV & real dashes:
    // right turn (+lateral) pushes left (-x); braking (-longitudinal) pushes forward/up (-y).
    const lat = finite(lateral) ? lateral : 0;
    const lon = finite(longitudinal) ? longitudinal : 0;
    const scale = Math.max(2, Math.hypot(lat, lon));
    return {x: -lat/scale*radius, y: lon/scale*radius};
  }
  root.RaceInstruments = {values,steeringDegrees,formatSteeringDegrees,inputTraceWindow,isAbsActive,absHighlightColor,duration,rpmReference,effectiveShiftRange,shiftProgress,revLights,revSweep,gearDisplay,gPointOffset};
  if (typeof module !== 'undefined') module.exports = root.RaceInstruments;
})(globalThis);
