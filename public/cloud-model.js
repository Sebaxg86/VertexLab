/* Shared cloud sync model for VertexLab (PC local app + static web viewer). */
(function(root){
 const HEX32=/^[0-9a-f]{32}$/;
 const DRIVE_ID=/^[A-Za-z0-9_-]{8,128}$/;

 function validSessionId(id){return typeof id==='string'&&HEX32.test(id);}
 function validDriveId(id){return typeof id==='string'&&DRIVE_ID.test(id);}

 function cloudRowToLibraryItem(row){
  if(!row||!validSessionId(row.id))return null;
  return {
   id:row.id,
   sim:row.sim==='iracing'?'iracing':'fh6',
   name:row.name||row.car_name||'Sesión',
   carOrdinal:Number(row.car_ordinal)||0,
   carId:row.car_id??null,
   carName:row.car_name||null,
   carClass:row.car_class??null,
   carPI:row.car_pi??null,
   brand:row.brand??null,
   trackId:row.track_id??null,
   trackName:row.track_name||null,
   trackConfig:row.track_config||null,
   sessionType:row.session_type||null,
   telemetrySource:row.telemetry_source||null,
   incidents:row.incidents??null,
   created:Number(row.created_epoch)||0,
   ended:row.ended_epoch??null,
   duration:row.duration??null,
   version:row.version??2,
   featured:!!row.featured,
   offset:Number(row.sync_offset)||0,
   preview:row.preview??null,
   availability:{local:false,cloud:true,temporary:false},
   cloud:{
    driveFolderId:row.drive_folder_id||null,
    driveMetaFileId:row.drive_meta_file_id||null,
    driveTelemetryFileId:row.drive_telemetry_file_id||null,
    telemetrySize:Number(row.telemetry_size)||0,
    telemetryEncoding:row.telemetry_encoding||'gzip',
    driveVideoFileId:row.drive_video_file_id||null,
    videoSize:row.video_size!=null?Number(row.video_size):null,
    videoMime:row.video_mime||null,
    videoName:row.video_name||null,
    updatedAt:row.updated_at||null
   }
  };
 }

 function mergeLibrary(localItems=[],cloudItems=[]){
  const merged=new Map();
  for(const item of localItems){
   if(!item||!item.id)continue;
   merged.set(item.id,{
    ...item,
    availability:{
     local:item.availability?.local!==false,
     cloud:item.availability?.cloud===true,
     temporary:item.availability?.temporary===true
    }
   });
  }
  for(const raw of cloudItems){
   const cloudItem=raw?.availability?raw:cloudRowToLibraryItem(raw);
   if(!cloudItem||!cloudItem.id)continue;
   const existing=merged.get(cloudItem.id);
   if(!existing){
    merged.set(cloudItem.id,cloudItem);
   }else{
    merged.set(cloudItem.id,{
     ...cloudItem,
     ...existing,
     featured:existing.featured||cloudItem.featured,
     availability:{
      local:existing.availability.local,
      cloud:true,
      temporary:existing.availability.temporary
     },
     cloud:cloudItem.cloud||existing.cloud||null
    });
   }
  }
  return [...merged.values()].sort((a,b)=>(b.created||0)-(a.created||0)||String(a.id).localeCompare(String(b.id)));
 }

 function driveMediaUrl(fileId){
  if(!validDriveId(fileId))throw Error('ID de archivo de Google Drive inválido');
  return 'https://www.googleapis.com/drive/v3/files/'+encodeURIComponent(fileId)+'?alt=media&acknowledgeAbuse=false';
 }

 function driveRangeRequest(fileId,start,end,accessToken){
  if(!accessToken||typeof accessToken!=='string')throw Error('Falta token de acceso de Google Drive');
  if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||start<0||end<start)throw Error('Rango de bytes inválido');
  return {
   url:driveMediaUrl(fileId),
   headers:{
    Authorization:'Bearer '+accessToken,
    Range:`bytes=${start}-${end}`
   }
  };
 }

 function chunkBounds(start,end,totalSize,chunkSize=1024*1024){
  if(!Number.isSafeInteger(totalSize)||totalSize<1)throw Error('Tamaño de video inválido');
  const clampedStart=Math.max(0,Math.min(totalSize-1,Math.trunc(start)));
  const clampedEnd=Math.max(clampedStart,Math.min(totalSize-1,Math.trunc(end)));
  const maxChunk=Math.max(64*1024,Math.min(2*1024*1024,Math.trunc(chunkSize)));
  const stop=Math.min(clampedEnd,clampedStart+maxChunk-1);
  return {start:clampedStart,end:stop,length:stop-clampedStart+1};
 }

 const playbackBlockSize=2*1024*1024;
 function playbackBlocks(start,end,totalSize){
  if(!Number.isSafeInteger(totalSize)||!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||
    start<0||end<start||end>=totalSize||end-start>=playbackBlockSize)throw Error('Rango de reproducción inválido');
  if(end-start+1<64*1024)return {blocks:[{start,end}],ahead:[]};
  const block=offset=>({start:offset,end:Math.min(totalSize-1,offset+playbackBlockSize-1)});
  const first=block(Math.floor(start/playbackBlockSize)*playbackBlockSize);
  const blocks=end<=first.end?[first]:[first,block(first.end+1)];
  const ahead=[];
  let next=blocks.at(-1).end+1;
  for(let i=0;i<2&&next<totalSize;i++){
   const part=block(next);
   ahead.push(part);
   next=part.end+1;
  }
  return {blocks,ahead};
 }

 function cleanCarName(value){
  if(typeof value!=='string')return null;
  const trimmed=value.trim();
  return trimmed&&!trimmed.startsWith('Vehículo #')?trimmed:null;
 }

 function staleCloudPatch(cloudItem,driveMeta,brandName=null){
  if(!cloudItem||!driveMeta||typeof driveMeta!=='object')return null;
  const sim=driveMeta.sim==='iracing'?'iracing':'fh6';
  const trackName=typeof driveMeta.trackName==='string'&&driveMeta.trackName.trim()?driveMeta.trackName.trim():null;
  if(sim!=='iracing'&&!trackName)return null;
  const patch={};
  if((cloudItem.sim||'fh6')!==sim)patch.sim=sim;
  const carName=cleanCarName(driveMeta.carName);
  const currentCar=cleanCarName(cloudItem.carName);
  if(carName&&!currentCar)patch.car_name=carName;
  const resolvedBrand=typeof brandName==='string'&&brandName.trim()?brandName.trim():(driveMeta.brand&&typeof driveMeta.brand==='object'&&driveMeta.brand.name?driveMeta.brand.name:typeof driveMeta.brand==='string'&&driveMeta.brand.trim()?driveMeta.brand.trim():null);
  if(resolvedBrand&&!cloudItem.brand)patch.brand=resolvedBrand;
  const pairs=[
   ['carId','car_id'],
   ['trackId','track_id'],
   ['trackName','track_name'],
   ['trackConfig','track_config'],
   ['sessionType','session_type'],
   ['telemetrySource','telemetry_source'],
   ['incidents','incidents']
  ];
  for(const [metaKey,colKey] of pairs){
   const target=driveMeta[metaKey];
   const current=cloudItem[metaKey];
   if(target!==undefined&&target!==null&&target!==''&&(current===undefined||current===null||current==='')){
    patch[colKey]=target;
   }
  }
  return Object.keys(patch).length?patch:null;
 }

 function mergeDriveMeta(cloudItem,driveMeta){
  const merged={...(cloudItem||{}),...(driveMeta||{})};
  if(cloudItem?.id)merged.id=cloudItem.id;
  merged.sim=(driveMeta?.sim||cloudItem?.sim)==='iracing'?'iracing':'fh6';
  merged.featured=!!(cloudItem?.featured??driveMeta?.featured);
  merged.offset=Number(cloudItem?.offset??driveMeta?.offset)||0;
  merged.availability=cloudItem?.availability||{local:true,cloud:true};
  merged.cloud=cloudItem?.cloud||null;
  return merged;
 }

 const api={validSessionId,validDriveId,cloudRowToLibraryItem,mergeLibrary,driveMediaUrl,driveRangeRequest,chunkBounds,playbackBlocks,staleCloudPatch,mergeDriveMeta};
 root.VertexCloudModel=api;
 if(typeof module!=='undefined')module.exports=api;
})(globalThis);
