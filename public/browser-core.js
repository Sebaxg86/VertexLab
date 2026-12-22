/* Same lap/distance rules as telemetry.analyze; no inferred missing readings. */
(function(root){
  const isFin=v=>typeof v==='number'&&Number.isFinite(v);
  function sameIracingContext(a,b){
    for(const key of ['sessionNum','iracingSessionId','iracingSubSessionId']){
      const va=a?.[key],vb=b?.[key];
      if(va!=null&&vb!=null&&va!==vb)return false;
    }
    return true;
  }
  const isValidCompleted=v=>Number.isInteger(v)&&v>=0;
  function isContinuousStep(prev,cur){
    if(!prev||!cur||!sameIracingContext(prev,cur)||cur.breakBefore)return false;
    if(!isFin(prev.t)||!isFin(cur.t))return false;
    const dt=cur.t-prev.t;
    if(dt<0||dt>1)return false;
    if(isFin(prev.timestamp)&&isFin(cur.timestamp)&&cur.timestamp<prev.timestamp)return false;
    if(isFin(prev.raceTime)&&isFin(cur.raceTime)&&(cur.raceTime+1e-3<prev.raceTime))return false;
    if(Math.hypot(cur.x-prev.x,cur.z-prev.z)>100)return false;
    return true;
  }
  function hasMidlapCompletedDrop(lrows){
    let maxCompleted=null,lastCompleted=null;
    for(const r of lrows){
      if(isValidCompleted(r.lapCompleted)){
        lastCompleted=r.lapCompleted;
        if(maxCompleted===null||r.lapCompleted>maxCompleted)maxCompleted=r.lapCompleted;
      }
    }
    return maxCompleted!==null&&lastCompleted<maxCompleted;
  }
  function preResetWindowEnd(rEnd,nxtRows,limitT){
    let contEnd=0;
    for(let idx=0;idx<nxtRows.length;idx++){
      const cand=nxtRows[idx];
      if(cand.t>limitT)break;
      if(idx>0&&!isContinuousStep(nxtRows[idx-1],cand))break;
      contEnd=idx+1;
    }
    const baseCompleted=rEnd?.lapCompleted;
    if(!isValidCompleted(baseCompleted)||contEnd===0)return {effEnd:contEnd,contEnd};
    const suffixMax=new Array(contEnd+1).fill(-1);
    for(let k=contEnd-1;k>=0;k--){
      const cc=nxtRows[k].lapCompleted;
      suffixMax[k]=(isValidCompleted(cc)&&cc>suffixMax[k+1])?cc:suffixMax[k+1];
    }
    let hi=baseCompleted;
    for(let k=0;k<contEnd;k++){
      const cc=nxtRows[k].lapCompleted;
      if(isValidCompleted(cc)){
        if(cc<hi&&suffixMax[k+1]<hi)return {effEnd:k,contEnd};
        if(cc>hi)hi=cc;
      }
    }
    return {effEnd:contEnd,contEnd};
  }
  function isMidlapPit(r){
    return r.onPitRoad===true||r.trackSurface===1||(r.trackSurface===2&&r.onPitRoad==null);
  }
  function medianStep(rows){
    const dts=[],limit=Math.min(rows.length,21);
    for(let i=1;i<limit;i++){
      const dt=rows[i].t-rows[i-1].t;
      if(isFin(dt)&&dt>0)dts.push(dt);
    }
    if(!dts.length)return 1/60;
    dts.sort((a,b)=>a-b);
    return Math.max(1/60,Math.min(1,dts[Math.floor(dts.length/2)]));
  }
  function inferTrackLengthM(laps){
    for(const lap of laps){
      for(const r of lap.rows){
        if(isFin(r.trackLengthM)&&r.trackLengthM>0)return r.trackLengthM;
      }
    }
    const ratios=[];
    for(const lap of laps){
      for(const r of lap.rows){
        if(isFin(r.lapDistPct)&&isFin(r.lapDist)&&r.lapDistPct>=0.5&&r.lapDist>100){
          ratios.push(r.lapDist/r.lapDistPct);
        }
      }
    }
    if(ratios.length){
      ratios.sort((a,b)=>a-b);
      return ratios[Math.floor(ratios.length/2)];
    }
    let maxSpan=0;
    for(const lap of laps){
      const lrows=lap.rows;
      if(lrows.length<2)continue;
      const p0=lrows[0].lapDistPct,p1=lrows.at(-1).lapDistPct,dEnd=lrows.at(-1).d;
      if(isFin(p0)&&isFin(p1)&&p0<=0.05&&p1>=0.95&&isFin(dEnd)&&dEnd>maxSpan)maxSpan=dEnd;
    }
    return maxSpan>100?maxSpan:null;
  }
  class LapBuilder{
    constructor(){this.laps=[];this.previousTime=-Infinity;this.count=0;this.isIracing=false;}
    push(raw){
      for(const key of ['t','timestamp','lap','x','z','speed'])if(!Number.isFinite(raw?.[key]))throw Error('Muestra de telemetría inválida');
      if(raw.t<0||raw.t<this.previousTime)throw Error('La telemetría no está ordenada');
      if(this.count===0)this.isIracing=raw.sim==='iracing';
      this.previousTime=raw.t;
      let lap=this.laps.at(-1),previous=lap?.rows.at(-1);
      if(!lap||raw.lap!==lap.number||raw.timestamp<previous.timestamp||(this.isIracing&&!isContinuousStep(previous,raw))){
        lap={number:raw.lap,rows:[],partial:true,id:this.laps.length};this.laps.push(lap);previous=null;
      }
      const row={...raw};
      const step=previous?Math.hypot(row.x-previous.x,row.z-previous.z):0;
      row.gap=!!(previous&&(row.breakBefore||row.t-previous.t>1||step>100));
      row.d=(previous?.d||0)+(row.gap?0:step);lap.rows.push(row);this.count++;
    }
    finish(){
      if(!this.count)throw Error('La sesión no contiene telemetría');
      if(this.isIracing&&this.laps.length){
        const isPitOnly=item=>item.rows.length>0&&item.rows.every(r=>r.onPitRoad===true||r.trackSurface===1||r.trackSurface===2)&&item.rows.some(r=>r.onPitRoad===true||r.trackSurface===1);
        const isParkedPitBox=item=>item.rows.length>0&&item.rows.every(r=>r.trackSurface===1)&&item.rows.at(-1).d<10;
        const merged=[];
        for(let i=0;i<this.laps.length;i++){
          const cur=this.laps[i];
          if(i+1<this.laps.length&&isPitOnly(cur)){
            const nxt=this.laps[i+1],cEnd=cur.rows.at(-1),nStart=nxt.rows[0];
            if(isContinuousStep(cEnd,nStart)&&nxt.number>=cur.number&&isFin(cEnd.lapDistPct)&&cEnd.lapDistPct>=0.90&&isFin(nStart.lapDistPct)&&nStart.lapDistPct<=0.05){
              const rebuilt=[];
              for(const src of cur.rows.concat(nxt.rows)){
                const r={...src},p=rebuilt.at(-1);
                const s=p?Math.hypot(r.x-p.x,r.z-p.z):0;
                const g=!!(p&&(r.breakBefore||r.t-p.t>1||s>100));
                r.gap=g;r.d=(p?.d||0)+(g?0:s);rebuilt.push(r);
              }
              merged.push({...nxt,rows:rebuilt,outlap:true});
              i++;continue;
            }
          }
          merged.push(cur);
        }
        const filtered=merged.filter(item=>!isParkedPitBox(item));
        this.laps=filtered.length?filtered:merged;
      }

      // Explicit iRacing rollback detection BEFORE official timing and BEFORE renumbering.
      if(this.isIracing&&this.laps.length>1){
        for(let i=1;i<this.laps.length;i++){
          const prevLap=this.laps[i-1],curLap=this.laps[i];
          if(curLap.number>=prevLap.number)continue;
          const pEnd=prevLap.rows.at(-1),cStart=curLap.rows[0];
          if(!isContinuousStep(pEnd,cStart))continue;
          const wrapped=isFin(pEnd.lapDistPct)&&isFin(cStart.lapDistPct)&&pEnd.lapDistPct>=0.85&&cStart.lapDistPct<=0.15;
          if(!wrapped){
            for(const target of [prevLap,curLap]){
              target.lapRollback=true;
              target.invalid=true;
              target.partial=true;
              target.recordEligible=false;
              target.invalidReason='lap_rollback';
            }
          }
        }
      }

      const trackLenM=this.isIracing?inferTrackLengthM(this.laps):null;

      const isValidCrossing=index=>{
        if(index+1>=this.laps.length)return false;
        const curLap=this.laps[index],nextLap=this.laps[index+1];
        if(curLap.lapRollback||nextLap.lapRollback)return false;
        if(nextLap.number!==curLap.number+1)return false;
        const rEnd=curLap.rows.at(-1),rNext=nextLap.rows[0];
        if(!isContinuousStep(rEnd,rNext))return false;
        if(isFin(rEnd.lapDistPct)&&isFin(rNext.lapDistPct)&&!(rEnd.lapDistPct>=0.85&&rNext.lapDistPct<=0.15))return false;
        if(hasMidlapCompletedDrop(curLap.rows))return false;
        if(preResetWindowEnd(rEnd,nextLap.rows,rNext.t+3).effEnd===0)return false;
        return true;
      };

      const extractOfficial=index=>{
        const lap=this.laps[index],lrows=lap.rows;
        if(this.isIracing&&lap.lapRollback)return {official:null,sdkInvalidated:false};
        if(!this.isIracing){
          for(let j=lrows.length-1;j>=0;j--){
            const val=lrows[j].officialLapTime;
            if(isFin(val)&&val>0)return {official:val,sdkInvalidated:false};
          }
          return {official:null,sdkInvalidated:false};
        }
        const crossing=isValidCrossing(index);
        if(!crossing)return {official:null,sdkInvalidated:false};
        const rEnd=lrows.at(-1);
        const rNext=this.laps[index+1].rows[0];
        let measuredDur=rNext.t-lrows[0].t;
        if(measuredDur<=0){
          let maxLt=0;for(const r of lrows)if(isFin(r.lapTime)&&r.lapTime>maxLt)maxLt=r.lapTime;
          measuredDur=maxLt;
        }
        const dtStep=medianStep(lrows);
        const tol=Math.max(0.35,Math.min(1.5,4*Math.max(dtStep,1/60)+0.005*Math.max(measuredDur,0)));
        const identicalTol=Math.max(0.10,2.5*dtStep);

        const nxtRows=this.laps[index+1].rows;
        const rawBaseline=rEnd.lapLastTime;
        const baseline=(isFin(rawBaseline)&&rawBaseline>0)?rawBaseline:null;
        const baseRaw=rEnd.lapLastTimeRaw;
        const baseRawNeg=isFin(baseRaw)&&baseRaw<0;
        const baseCompleted=rEnd.lapCompleted;
        const baseCompletedValid=isValidCompleted(baseCompleted);

        // Scan the full SDK publication window before accepting identical times or embedded fallbacks.
        const pubWindowS=3;
        const identicalMinWindowS=2;
        const limitT=rNext.t+pubWindowS;

        let changedVal=null;
        let invalidatedAfterChange=false;
        let negConfirmed=false;
        let baselineCleared=false;
        let lastBaselineT=null;
        let lastCandT=rNext.t;
        let sawCandCompleted=false;
        let anyCompletedInc=false;
        let lastValidCompleted=null;

        const {effEnd,contEnd}=preResetWindowEnd(rEnd,nxtRows,limitT);
        if(effEnd===0)return {official:null,sdkInvalidated:false};

        for(let cIdx=0;cIdx<effEnd;cIdx++){
          const cand=nxtRows[cIdx];
          lastCandT=cand.t;
          const candCompletedValid=isValidCompleted(cand.lapCompleted);
          if(candCompletedValid){sawCandCompleted=true;lastValidCompleted=cand.lapCompleted;}
          const completedInc=baseCompletedValid&&candCompletedValid&&cand.lapCompleted>baseCompleted;
          if(completedInc)anyCompletedInc=true;
          const rawLast=cand.lapLastTimeRaw;
          const val=cand.lapLastTime;
          if(isFin(rawLast)&&rawLast<0){
            if(changedVal!==null){invalidatedAfterChange=true;changedVal=null;}
            if(!baseRawNeg||completedInc||cand.t>=rNext.t+1.5)negConfirmed=true;
          }else if(isFin(val)&&val>0){
            if(baseline===null||Math.abs(val-baseline)>1e-5){
              changedVal=val;
              invalidatedAfterChange=false;
              negConfirmed=false;
              baselineCleared=false;
            }else if(!baselineCleared&&!invalidatedAfterChange){
              lastBaselineT=cand.t;
            }
          }else if(baseline!==null&&changedVal===null){
            baselineCleared=true;
          }
        }

        if(invalidatedAfterChange||(changedVal===null&&negConfirmed))return {official:null,sdkInvalidated:true};
        if(baseCompletedValid&&lastValidCompleted!==null&&lastValidCompleted<baseCompleted&&!anyCompletedInc)return {official:null,sdkInvalidated:false};
        if(changedVal!==null){
          return Math.abs(changedVal-measuredDur)<=tol?{official:changedVal,sdkInvalidated:false}:{official:null,sdkInvalidated:false};
        }
        if(baselineCleared)return {official:null,sdkInvalidated:false};

        const fullWindowSeen=(lastCandT-rNext.t)>=identicalMinWindowS;
        if(baseline!==null&&anyCompletedInc&&lastBaselineT!==null&&fullWindowSeen&&(lastBaselineT-rNext.t)>=identicalMinWindowS&&Math.abs(baseline-measuredDur)<=identicalTol){
          return {official:baseline,sdkInvalidated:false};
        }

        // Never let embedded officialLapTime reintroduce a stale baseline, unadvanced lap, or post-reset sample.
        if(effEnd<contEnd)return {official:null,sdkInvalidated:false};
        if(baseCompletedValid&&sawCandCompleted&&!anyCompletedInc)return {official:null,sdkInvalidated:false};
        if(lastBaselineT!==null)return {official:null,sdkInvalidated:false};

        for(let j=lrows.length-1;j>=0;j--){
          const val=lrows[j].officialLapTime;
          if(isFin(val)&&val>0){
            if(Math.abs(val-measuredDur)>tol)return {official:null,sdkInvalidated:false};
            if(baseline!==null&&Math.abs(val-baseline)<=1e-5)return {official:null,sdkInvalidated:false};
            return {official:val,sdkInvalidated:false};
          }
        }
        return {official:null,sdkInvalidated:false};
      };

      const isCompleteNonIracing=index=>{
        const lap=this.laps[index],lrows=lap.rows;
        if(lrows.length<2||lrows.some(row=>row.gap)||lap.outlap)return false;
        const firstPct=lrows[0].lapDistPct,lastPct=lrows.at(-1).lapDistPct,firstSurface=lrows[0].trackSurface;
        if((isFin(firstPct)&&firstPct>0.05)||firstSurface===1||firstSurface===2)return false;
        if(isFin(lastPct)&&lastPct<0.90)return false;
        if(index>0&&index<this.laps.length-1)return true;
        const lt0=lrows[0].lapTime;
        let maxLt=0;
        for(const r of lrows)if(isFin(r.lapTime)&&r.lapTime>maxLt)maxLt=r.lapTime;
        if(!isFin(lt0)||maxLt<=0)return false;
        if(index===0&&this.laps.length>1)return lt0>=0&&lt0<=1&&this.laps[1].number!==lap.number;
        if(index===this.laps.length-1){
          if(!(lt0>=0&&lt0<=1))return false;
          const lineRow=index>0?lrows[0]:(lrows.find(r=>isFin(r.lapTime)&&r.lapTime>0)||lrows[0]);
          const closeDist=Math.hypot(lrows.at(-1).x-lineRow.x,lrows.at(-1).z-lineRow.z);
          const lapD=lrows.at(-1).d;
          let refD=0;
          for(let j=0;j<this.laps.length-1;j++){const pr=this.laps[j].rows;if(pr.length>1&&pr.at(-1).d>100)refD=pr.at(-1).d;}
          if(refD>0)return closeDist<=60&&lapD>=refD*.85;
          return lapD>=200&&maxLt>=10&&closeDist<=60;
        }
        return false;
      };

      const medianPctStep=lrows=>{
        const dps=[],limit=Math.min(lrows.length,21);
        for(let i=1;i<limit;i++){
          const p0=lrows[i-1].lapDistPct,p1=lrows[i].lapDistPct;
          if(isFin(p0)&&isFin(p1)){const dp=p1-p0;if(dp>0&&dp<0.2)dps.push(dp);}
        }
        if(!dps.length)return 0;
        dps.sort((a,b)=>a-b);
        return dps[Math.floor(dps.length/2)];
      };

      const classifyIracing=(index,official,sdkInvalidated)=>{
        const lap=this.laps[index],lrows=lap.rows,r0=lrows[0],r1=lrows.at(-1);
        const dtStep=medianStep(lrows),pctStep=medianPctStep(lrows);
        const isRollback=!!lap.lapRollback;
        const isOutlap=!!(lap.outlap||r0.onPitRoad===true||r0.trackSurface===1||(r0.trackSurface===2&&r0.onPitRoad!==false));
        if(isOutlap)lap.outlap=true;
        const pitRoad=lrows.slice(1).some(isMidlapPit);
        const hasGap=lrows.length<2||lrows.some(r=>r.gap);

        const lt0=r0.lapTime;
        let maxLt=0;for(const r of lrows)if(isFin(r.lapTime)&&r.lapTime>maxLt)maxLt=r.lapTime;
        const startSpeedMs=isFin(r0.speed)?Math.max(0,r0.speed)/3.6:0;
        const endSpeedMs=isFin(r1.speed)?Math.max(0,r1.speed)/3.6:0;
        const standingStart=(index===0&&startSpeedMs<(10/3.6)&&isFin(lt0)&&lt0>=0&&lt0<=1.5);

        let clockMismatch=false;
        if(!isOutlap){
          const rawLt0=r0.lapCurrentTimeRaw;
          if(isFin(rawLt0)){
            if(rawLt0<0){
              if(!lrows.slice(1).some(r=>r.t<=r0.t+1&&isFin(r.lapCurrentTimeRaw)&&r.lapCurrentTimeRaw>=0))clockMismatch=true;
            }else if(rawLt0>2){
              if(!lrows.slice(1).some(r=>r.t<=r0.t+1&&isFin(r.lapCurrentTimeRaw)&&r.lapCurrentTimeRaw>=0&&r.lapCurrentTimeRaw<=2))clockMismatch=true;
            }
          }
          if(isFin(lt0)&&!(lt0>=0&&lt0<=Math.max(1.5,3*dtStep)))clockMismatch=true;
          if((!isFin(lt0)||maxLt<=0)&&official===null&&index===this.laps.length-1)clockMismatch=true;
        }

        const firstPct=r0.lapDistPct,lastPct=r1.lapDistPct;
        let startOk=true;
        if(isFin(firstPct)){
          if(standingStart)startOk=(firstPct<=0.15||firstPct>=0.85);
          else if(trackLenM!==null){
            const maxStartM=Math.max(65,Math.min(150,startSpeedMs*Math.max(dtStep,1/60)*6+45));
            startOk=(firstPct*trackLenM<=maxStartM)||(pctStep>0&&firstPct<=pctStep*1.25&&firstPct<=0.05);
          }else startOk=(firstPct<=0.025);
        }
        let endOk=true;
        if(isFin(lastPct)){
          if(trackLenM!==null){
            const maxEndM=Math.max(75,Math.min(180,endSpeedMs*Math.max(dtStep,1/60)*6+55));
            endOk=((1-lastPct)*trackLenM<=maxEndM)||(pctStep>0&&(1-lastPct)<=pctStep*1.25&&lastPct>=0.95);
          }else endOk=(lastPct>=(dtStep>=0.4?0.94:0.96));
        }

        let crossingOk=false;
        if(index<this.laps.length-1){
          if(isValidCrossing(index)){
            const nStart=this.laps[index+1].rows[0],nPct=nStart.lapDistPct;
            const nSpeedMs=isFin(nStart.speed)?Math.max(0,nStart.speed)/3.6:0;
            if(isFin(nPct)){
              if(trackLenM!==null){
                const nMaxM=Math.max(65,Math.min(150,nSpeedMs*Math.max(dtStep,1/60)*6+45));
                crossingOk=(nPct*trackLenM<=nMaxM);
              }else crossingOk=(nPct<=0.025);
            }else crossingOk=true;
          }
          if(index===0&&!(isFin(lt0)&&lt0>=0&&lt0<=Math.max(1.5,3*dtStep)&&maxLt>0))crossingOk=false;
        }else{
          // Never certify a final iRacing lap without a confirmed subsequent crossing and SDK publication.
          crossingOk=false;
        }

        if(hasMidlapCompletedDrop(lrows))crossingOk=false;
        const invalid=isRollback||clockMismatch||sdkInvalidated;
        const partial=isRollback||invalid||isOutlap||pitRoad||hasGap||!startOk||!endOk||!crossingOk;
        const timingSource=official!==null?'official':'estimated';
        const recordEligible=!partial&&!isOutlap&&!invalid&&!isRollback&&timingSource==='official';

        let invalidReason=null;
        if(isRollback)invalidReason='lap_rollback';
        else if(isOutlap)invalidReason='outlap';
        else if(pitRoad)invalidReason='pit_road';
        else if(hasGap)invalidReason='gap';
        else if(clockMismatch)invalidReason='clock_mismatch';
        else if(sdkInvalidated)invalidReason='sdk_invalidated';
        else if(!startOk||!endOk)invalidReason='incomplete_coverage';
        else if(!crossingOk)invalidReason='unconfirmed_crossing';
        else if(timingSource!=='official')invalidReason='no_official_time';

        lap.lapRollback=isRollback;
        lap.invalid=invalid;
        lap.partial=partial;
        lap.timingSource=timingSource;
        lap.recordEligible=recordEligible;
        lap.invalidReason=invalidReason;
      };

      this.laps.forEach((lap,i)=>{
        const {official,sdkInvalidated}=extractOfficial(i);
        if(official!==null)lap.officialTime=official;
        if(this.isIracing){
          classifyIracing(i,official,sdkInvalidated);
        }else{
          lap.partial=!isCompleteNonIracing(i);
          lap.lapRollback=false;
          lap.invalid=false;
          lap.timingSource=official!==null?'official':'estimated';
          lap.recordEligible=!lap.partial&&!lap.outlap;
          lap.invalidReason=lap.partial?'incomplete':null;
        }
      });
      this.laps.forEach((lap,i)=>{
        lap.id=i;
        if(this.isIracing){lap.iracingLap=lap.number;lap.number=i;}
      });
      return this.laps;
    }
  }
  function analyze(rows){const builder=new LapBuilder();for(const row of rows)builder.push(row);return builder.finish();}
  function metadata(meta){
    if(!meta||typeof meta!=='object'||typeof meta.name!=='string'||meta.name.length>256||!Number.isFinite(meta.created)||![1,2].includes(meta.version??1))throw Error('Metadatos de sesión inválidos');
    for(const segment of meta.syncSegments||[])if(!['tStart','tEnd','videoStart'].every(k=>Number.isFinite(segment?.[k]))||segment.tEnd<segment.tStart)throw Error('Sincronización inválida');
    return meta;
  }
  function preview(laps,meta){
    const free=meta.automatic===false&&!laps.some(l=>l.rows.some(r=>(r.racePosition||0)>0||(r.lapTime||0)>0));
    const choices=free?[{rows:laps.flatMap(l=>l.rows),source:'session'}]:[laps[1],laps[0]].filter(Boolean);
    for(const lap of choices){const rows=lap.rows;if(rows.length<2)continue;
      let xmin=Infinity,xmax=-Infinity,zmin=Infinity,zmax=-Infinity;
      for(const r of rows){xmin=Math.min(xmin,r.x);xmax=Math.max(xmax,r.x);zmin=Math.min(zmin,r.z);zmax=Math.max(zmax,r.z);}
      if(Math.max(xmax-xmin,zmax-zmin)<.01)continue;
      const scale=Math.min(80/(xmax-xmin||1),48/(zmax-zmin||1)),stride=Math.max(1,Math.ceil(rows.length/180)),commands=[];
      rows.forEach((r,i)=>{const previous=rows[i-1],gap=!previous||r.gap||r.breakBefore||r.t-previous.t>1||Math.hypot(r.x-previous.x,r.z-previous.z)>100;if(i%stride&&!gap&&i!==rows.length-1)return;commands.push(`${gap?'M':'L'}${(48+(r.x-(xmin+xmax)/2)*scale).toFixed(2)},${(32-(r.z-(zmin+zmax)/2)*scale).toFixed(2)}`);});
      return {path:commands.join(' '),source:free?'session':'lap',recordedLap:lap.id+1,recordedLapNumber:lap.number+1,partial:lap.partial};
    }return null;
  }
  root.VertexBrowserCore={LapBuilder,analyze,metadata,preview};if(typeof module!=='undefined')module.exports=root.VertexBrowserCore;
})(globalThis);
