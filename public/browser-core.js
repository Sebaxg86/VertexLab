/* Same lap/distance rules as telemetry.analyze; no inferred missing readings. */
(function(root){
  class LapBuilder{
    constructor(){this.laps=[];this.previousTime=-Infinity;this.count=0;this.isIracing=false;}
    push(raw){
      for(const key of ['t','timestamp','lap','x','z','speed'])if(!Number.isFinite(raw?.[key]))throw Error('Muestra de telemetría inválida');
      if(raw.t<0||raw.t<this.previousTime)throw Error('La telemetría no está ordenada');
      if(this.count===0)this.isIracing=raw.sim==='iracing';
      this.previousTime=raw.t;
      let lap=this.laps.at(-1),previous=lap?.rows.at(-1);
      const step0=previous?Math.hypot(raw.x-previous.x,raw.z-previous.z):0;
      const gap0=!!(previous&&(raw.breakBefore||raw.t-previous.t>1||step0>100));
      if(!lap||raw.lap!==lap.number||raw.timestamp<previous.timestamp||(this.isIracing&&gap0)){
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
        const isPitOnly=item=>item.rows.length>0&&item.rows.every(r=>r.trackSurface===1||r.trackSurface===2||r.onPitRoad);
        const isParkedPitBox=item=>item.rows.length>0&&item.rows.every(r=>r.trackSurface===1)&&item.rows.at(-1).d<10;
        const merged=[];
        for(let i=0;i<this.laps.length;i++){
          const cur=this.laps[i];
          if(i+1<this.laps.length&&isPitOnly(cur)){
            const nxt=this.laps[i+1],cEnd=cur.rows.at(-1),nStart=nxt.rows[0];
            const dt=nStart.t-cEnd.t,step=Math.hypot(nStart.x-cEnd.x,nStart.z-cEnd.z);
            if(!nStart.breakBefore&&dt>=0&&dt<=1&&step<=100&&Number.isFinite(cEnd.lapDistPct)&&cEnd.lapDistPct>=0.90&&Number.isFinite(nStart.lapDistPct)&&nStart.lapDistPct<=0.05){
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
      const extractOfficial=index=>{
        const lrows=this.laps[index].rows;
        for(let j=lrows.length-1;j>=0;j--){
          const val=lrows[j].officialLapTime;
          if(Number.isFinite(val)&&val>0)return val;
        }
        if(this.isIracing&&index+1<this.laps.length){
          const rEnd=lrows.at(-1),nxtRows=this.laps[index+1].rows,rNext=nxtRows[0];
          const step=Math.hypot(rNext.x-rEnd.x,rNext.z-rEnd.z);
          if(!rNext.breakBefore&&rNext.t-rEnd.t>=0&&rNext.t-rEnd.t<=1&&step<=100){
            const baseline=rEnd.lapLastTime;
            let maxLt=0;for(const r of lrows)if(Number.isFinite(r.lapTime)&&r.lapTime>maxLt)maxLt=r.lapTime;
            const dur=Math.max(rEnd.t-lrows[0].t,maxLt),limitT=rNext.t+2;
            for(const cand of nxtRows){
              if(cand.t>limitT)break;
              const val=cand.lapLastTime;
              if(Number.isFinite(val)&&val>0&&(baseline==null||Math.abs(val-baseline)>1e-5)){
                if(Math.abs(val-dur)<=5)return val;
                break;
              }
            }
          }
        }
        return null;
      };
      const isComplete=(index,official=null)=>{
        const lap=this.laps[index],lrows=lap.rows;
        if(lrows.length<2||lrows.some(row=>row.gap)||lap.outlap)return false;
        const firstPct=lrows[0].lapDistPct,lastPct=lrows.at(-1).lapDistPct,firstSurface=lrows[0].trackSurface;
        if((Number.isFinite(firstPct)&&firstPct>0.05)||firstSurface===1||firstSurface===2)return false;
        if(Number.isFinite(lastPct)&&lastPct<0.90)return false;
        if((index>0||this.isIracing)&&index<this.laps.length-1){
          if(!this.isIracing)return true;
          if(index===0&&!(Number.isFinite(lrows[0].lapTime)&&lrows[0].lapTime>=0&&lrows[0].lapTime<=1&&
            lrows.some(r=>Number.isFinite(r.lapTime)&&r.lapTime>0)))return false;
          if(Number.isFinite(official)&&official>0)return true;
          const nextLap=this.laps[index+1],rEnd=lrows.at(-1),nStart=nextLap.rows[0];
          const dt=nStart.t-rEnd.t,step=Math.hypot(nStart.x-rEnd.x,nStart.z-rEnd.z);
          const pctResetOk=!Number.isFinite(nStart.lapDistPct)||nStart.lapDistPct<=0.05;
          return nextLap.number===lap.number+1&&!nStart.breakBefore&&dt>=0&&dt<=1&&step<=100&&pctResetOk;
        }
        const lt0=lrows[0].lapTime;
        let maxLt=0;
        for(const r of lrows)if(Number.isFinite(r.lapTime)&&r.lapTime>maxLt)maxLt=r.lapTime;
        if(!Number.isFinite(lt0)||maxLt<=0)return false;
        if(index===0&&this.laps.length>1)return lt0>=0&&lt0<=1&&this.laps[1].number!==lap.number;
        if(index===this.laps.length-1){
          if(!(lt0>=0&&lt0<=1))return false;
          const lineRow=index>0?lrows[0]:(lrows.find(r=>Number.isFinite(r.lapTime)&&r.lapTime>0)||lrows[0]);
          const closeDist=Math.hypot(lrows.at(-1).x-lineRow.x,lrows.at(-1).z-lineRow.z);
          const lapD=lrows.at(-1).d;
          let refD=0;
          for(let j=0;j<this.laps.length-1;j++){const pr=this.laps[j].rows;if(pr.length>1&&pr.at(-1).d>100)refD=pr.at(-1).d;}
          if(refD>0)return closeDist<=60&&lapD>=refD*.85;
          return lapD>=200&&maxLt>=10&&closeDist<=60;
        }
        return false;
      };
      this.laps.forEach((lap,i)=>{
        const official=extractOfficial(i);
        if(official!==null)lap.officialTime=official;
        if(this.isIracing&&(lap.rows[0].trackSurface===1||lap.rows[0].trackSurface===2))lap.outlap=true;
        lap.partial=!isComplete(i,official);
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
