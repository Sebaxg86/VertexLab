const test=require('node:test'),assert=require('node:assert/strict');
const Cloud=require('../public/cloud-model.js');
const Home=require('../public/home-model.js');
const Media=require('../public/browser-media.js');

const ID_A='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const ID_B='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';
const ID_C='cccccccccccccccccccccccccccccccc';

test('mergeLibrary combines local and cloud sessions by id without duplicating entries',()=>{
 const local=[
  {id:ID_A,name:'Local only',created:100,featured:false,availability:{local:true,cloud:false}},
  {id:ID_B,name:'Both',created:200,featured:false,availability:{local:true,cloud:false}}
 ];
 const cloud=[
  {id:ID_B,name:'Both',car_ordinal:12,created_epoch:200,featured:true,drive_folder_id:'folder_bbbbbb',drive_meta_file_id:'meta_bbbbbbbb',drive_telemetry_file_id:'tel_bbbbbbbbb',drive_video_file_id:'vid_bbbbbbbbb',video_size:123456,video_mime:'video/mp4'},
  {id:ID_C,name:'Cloud only',car_ordinal:99,created_epoch:300,featured:false,drive_folder_id:'folder_cccccc',drive_meta_file_id:'meta_cccccccc',drive_telemetry_file_id:'tel_ccccccccc',drive_video_file_id:'vid_ccccccccc',video_size:987654,video_mime:'video/mp4'}
 ];
 const merged=Cloud.mergeLibrary(local,cloud);
 assert.equal(merged.length,3);
 assert.deepEqual(merged.map(i=>i.id),[ID_C,ID_B,ID_A]);
 assert.deepEqual(merged[0].availability,{local:false,cloud:true,temporary:false});
 assert.deepEqual(merged[1].availability,{local:true,cloud:true,temporary:false});
 assert.equal(merged[1].featured,true);
 assert.equal(merged[1].cloud.driveVideoFileId,'vid_bbbbbbbbb');
 assert.deepEqual(merged[2].availability,{local:true,cloud:false,temporary:false});
});

test('home actions enable Drive sync, download and cloud delete only when Drive is connected',()=>{
 const localOnly={id:ID_A,availability:{local:true,cloud:false}};
 const cloudOnly={id:ID_C,availability:{local:false,cloud:true}};
 const both={id:ID_B,availability:{local:true,cloud:true}};

 assert.equal(Home.actions(localOnly,null,{connected:true}).find(a=>a.key==='sync').enabled,true);
 assert.equal(Home.actions(localOnly,ID_A,{connected:true}).find(a=>a.key==='sync').enabled,false);
 assert.equal(Home.actions(both,null,{connected:true}).some(a=>a.key==='sync'),false);
 assert.equal(Home.actions(cloudOnly,null,{connected:true}).find(a=>a.key==='download').enabled,true);
 assert.equal(Home.actions(cloudOnly,null,{connected:true}).find(a=>a.key==='delete-cloud').enabled,true);
 assert.equal(Home.actions(cloudOnly,null,{connected:true}).find(a=>a.key==='delete-all').enabled,true);
 assert.equal(Home.actions(cloudOnly,null,{connected:false}).find(a=>a.key==='download').enabled,false);
});

test('driveRangeRequest validates file ids, tokens and byte ranges',()=>{
 const req=Cloud.driveRangeRequest('1AbCdEfGhIjKlMnOp',1024,2047,'ya29.token');
 assert.equal(req.url,'https://www.googleapis.com/drive/v3/files/1AbCdEfGhIjKlMnOp?alt=media&acknowledgeAbuse=false');
 assert.equal(req.headers.Authorization,'Bearer ya29.token');
 assert.equal(req.headers.Range,'bytes=1024-2047');
 assert.throws(()=>Cloud.driveRangeRequest('../bad',0,10,'tok'));
 assert.throws(()=>Cloud.driveRangeRequest('1AbCdEfGhIjKlMnOp',10,5,'tok'));
 assert.throws(()=>Cloud.driveRangeRequest('1AbCdEfGhIjKlMnOp',0,10,''));
});

test('cloudResponse streams HTTP 206 byte ranges on demand without reading the full video',async()=>{
 const total=3*1024*1024;
 const calls=[];
 const fetchRange=async(start,end)=>{
  calls.push([start,end]);
  const out=new Uint8Array(end-start+1);
  for(let i=0;i<out.length;i++)out[i]=(start+i)%251;
  return out;
 };
 const head=Media.cloudResponse(new Request('https://example.test/__vertex_media/'+ID_C+'/video',{method:'HEAD'}),{size:total,type:'video/mp4'},fetchRange);
 assert.equal(head.status,200);
 assert.equal(head.headers.get('Content-Length'),String(total));
 assert.equal(calls.length,0);

 const partial=Media.cloudResponse(new Request('https://example.test/__vertex_media/'+ID_C+'/video',{headers:{Range:'bytes=100-1099'}}),{size:total,type:'video/mp4'},fetchRange);
 assert.equal(partial.status,206);
 assert.equal(partial.headers.get('Content-Range'),`bytes 100-1099/${total}`);
 const data=new Uint8Array(await partial.arrayBuffer());
 assert.equal(data.length,1000);
 assert.equal(data[0],100%251);
 assert.equal(data[999],1099%251);
 assert.deepEqual(calls,[[100,1099]]);

 const bad=Media.cloudResponse(new Request('https://example.test/__vertex_media/'+ID_C+'/video',{headers:{Range:`bytes=${total}-${total+10}`}}),{size:total,type:'video/mp4'},fetchRange);
 assert.equal(bad.status,416);

 // Open-ended range on a large video caps to an 8 MiB 206 window
 const large=100*1024*1024;
 const windowed=Media.cloudResponse(new Request('https://example.test/__vertex_media/'+ID_C+'/video',{headers:{Range:'bytes=0-'}}),{size:large,type:'video/mp4'},fetchRange);
 assert.equal(windowed.status,206);
 assert.equal(windowed.headers.get('Content-Range'),`bytes 0-${8*1024*1024-1}/${large}`);
 assert.equal(windowed.headers.get('Content-Length'),String(8*1024*1024));
});

test('cloud-client initializes cleanly with default public Supabase and Google OAuth config',()=>{
 require('../public/cloud-client.js');
 assert.ok(globalThis.VertexCloud);
 const st=globalThis.VertexCloud.state();
 assert.equal(st.configured,true);
 assert.equal(st.signedIn,false);
 assert.equal(st.driveConnected,false);
 assert.ok(st.googleClientId&&st.googleClientId.endsWith('.apps.googleusercontent.com'));
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'https://app.vertexlab.racing',pathname:'/'}),'https://app.vertexlab.racing/');
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'https://app.vertexlab.racing',pathname:'/index.html'}),'https://app.vertexlab.racing/');
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'http://127.0.0.1:8766',pathname:'/'}),'http://127.0.0.1:8766/');
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'http://127.0.0.1:8766',pathname:'/index.html'}),'http://127.0.0.1:8766/');
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'https://sebaxg86.github.io',pathname:'/VertexLab/index.html'}),'https://sebaxg86.github.io/VertexLab/');
 assert.equal(globalThis.VertexCloud.redirectUri({origin:'https://sebaxg86.github.io',pathname:'/VertexLab'}),'https://sebaxg86.github.io/VertexLab/');
});

test('Drive playback reuses aligned blocks across seeks and leaves tiny browser probes exact',()=>{
 const mib=1024*1024;
 const first=Cloud.playbackBlocks(0,mib-1,9*mib);
 const next=Cloud.playbackBlocks(mib,2*mib-1,9*mib);
 assert.deepEqual(first,next);
 assert.deepEqual(first.ahead,[{start:2*mib,end:4*mib-1},{start:4*mib,end:6*mib-1}]);
 const crossing=Cloud.playbackBlocks(7*mib+100,8*mib+99,9*mib);
 assert.deepEqual(crossing.blocks,[{start:6*mib,end:8*mib-1},{start:8*mib,end:9*mib-1}]);
 assert.deepEqual(crossing.ahead,[]);
 assert.deepEqual(Cloud.playbackBlocks(0,1,9*mib),{blocks:[{start:0,end:1}],ahead:[]});
});

test('cloudRowToLibraryItem preserves iRacing multi-sim fields while defaulting legacy Forza rows to fh6',()=>{
 const irRow={
  id:ID_A,
  sim:'iracing',
  name:'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
  car_ordinal:0,
  car_id:216,
  car_name:'BMW M2 Racing (G87)',
  brand:'BMW M',
  track_id:554,
  track_name:'Charlotte Motor Speedway',
  track_config:'2025 Roval',
  session_type:'Offline Testing',
  telemetry_source:'ibt',
  incidents:1,
  created_epoch:500,
  drive_folder_id:'folder_aaaaaa',
  drive_meta_file_id:'meta_aaaaaaaa',
  drive_telemetry_file_id:'tel_aaaaaaaaa'
 };
 const legacyFh6={
  id:ID_B,
  name:'Horizon Sprint',
  car_ordinal:1009,
  car_name:'2022 Toyota GR86',
  created_epoch:400,
  drive_folder_id:'folder_bbbbbb',
  drive_meta_file_id:'meta_bbbbbbbb',
  drive_telemetry_file_id:'tel_bbbbbbbbb'
 };
 const irItem=Cloud.cloudRowToLibraryItem(irRow);
 const fhItem=Cloud.cloudRowToLibraryItem(legacyFh6);
 assert.equal(irItem.sim,'iracing');
 assert.equal(irItem.carName,'BMW M2 Racing (G87)');
 assert.equal(irItem.trackName,'Charlotte Motor Speedway');
 assert.equal(irItem.trackConfig,'2025 Roval');
 assert.equal(irItem.sessionType,'Offline Testing');
 assert.equal(irItem.incidents,1);
 assert.equal(fhItem.sim,'fh6');

 const merged=Cloud.mergeLibrary([],[irItem,fhItem]);
 const pageIr=Home.page(merged,0,12,'iracing');
 assert.deepEqual(pageIr.availableSims,['iracing','fh6']);
 assert.deepEqual(pageIr.items.map(i=>i.id),[ID_A]);
 const pageFh=Home.page(merged,0,12,'fh6');
 assert.deepEqual(pageFh.items.map(i=>i.id),[ID_B]);
});

test('staleCloudPatch heals legacy pre-0.3.0 iRacing rows from Drive meta.json and mergeDriveMeta preserves rich fields',()=>{
 const staleRow=Cloud.cloudRowToLibraryItem({
  id:ID_A,
  sim:'fh6',
  name:'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
  car_ordinal:0,
  car_name:'Vehículo #0',
  brand:null,
  track_name:null,
  track_config:null,
  session_type:null,
  created_epoch:1796759736,
  featured:true,
  sync_offset:0.25,
  drive_folder_id:'folder_aaaaaa',
  drive_meta_file_id:'meta_aaaaaaaa',
  drive_telemetry_file_id:'tel_aaaaaaaaa'
 });
 const driveMeta={
  id:ID_A,
  sim:'iracing',
  name:'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
  carOrdinal:0,
  carId:216,
  carName:'BMW M2 Racing (G87)',
  trackId:554,
  trackName:'Charlotte Motor Speedway',
  trackConfig:'2025 Roval',
  sessionType:'Offline Testing',
  telemetrySource:'ibt',
  incidents:0,
  created:1796759736,
  featured:false,
  offset:0
 };
 const patch=Cloud.staleCloudPatch(staleRow,driveMeta,'BMW M');
 assert.deepEqual(patch,{
  sim:'iracing',
  car_name:'BMW M2 Racing (G87)',
  brand:'BMW M',
  car_id:216,
  track_id:554,
  track_name:'Charlotte Motor Speedway',
  track_config:'2025 Roval',
  session_type:'Offline Testing',
  telemetry_source:'ibt',
  incidents:0
 });

 // Once healed, staleCloudPatch returns null (no redundant PATCH)
 const healedItem=Cloud.cloudRowToLibraryItem({
  id:ID_A,
  ...patch,
  name:staleRow.name,
  created_epoch:1796759736
 });
 assert.equal(Cloud.staleCloudPatch(healedItem,driveMeta,'BMW M'),null);

 // Plain FH6 sessions without track metadata never trigger unnecessary patches
 const fh6Item=Cloud.cloudRowToLibraryItem({id:ID_B,sim:'fh6',name:'GR86',car_ordinal:3761,car_name:'2022 Toyota GR86',created_epoch:500});
 assert.equal(Cloud.staleCloudPatch(fh6Item,{id:ID_B,name:'GR86',carOrdinal:3761,created:500}),null);

 // mergeDriveMeta preserves Drive meta.json iRacing fields without losing cloud/featured/offset state
 const merged=Cloud.mergeDriveMeta(staleRow,driveMeta);
 assert.equal(merged.sim,'iracing');
 assert.equal(merged.carName,'BMW M2 Racing (G87)');
 assert.equal(merged.trackName,'Charlotte Motor Speedway');
 assert.equal(merged.trackConfig,'2025 Roval');
 assert.equal(merged.sessionType,'Offline Testing');
 assert.equal(merged.featured,true);
 assert.equal(merged.offset,0.25);
 assert.equal(merged.cloud.driveMetaFileId,'meta_aaaaaaaa');
});
