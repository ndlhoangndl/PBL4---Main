const $=s=>document.querySelector(s), api=async(url,opt={})=>{const r=await fetch(url,{...opt,headers:{...(opt.body instanceof FormData?{}:{'Content-Type':'application/json'}),...(opt.headers||{})}});let x=await r.json().catch(()=>({}));if(!r.ok)throw Object.assign(Error(typeof x.detail==='string'?x.detail:'Yêu cầu thất bại'),{status:r.status});return x};let socket,recorder,mediaStream,toastTimer;
function toast(s){const e=$('#toast');e.textContent=s;e.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>e.classList.remove('show'),2800)}
function connect(){socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/ws`);socket.onmessage=e=>{let m=JSON.parse(e.data);if(m.type==='frame')draw(m);if(m.type==='status'){renderModels(m.models);setLock(m.locked)};if(m.type==='face_verification')setFaceVerification(m.active);if(m.type==='enrollment')setEnrollmentMode(m.active);if(m.type==='event')addEvent(m,true);if(m.type==='lock')setLock(m.locked);if(m.type==='voice_pending'){let p=$('#pendingVoice');p.textContent=`Chờ giọng nói: ${m.user} · ${m.seconds}s`;p.classList.remove('hidden');toast('Khuôn mặt hợp lệ. Hãy xác thực giọng nói.')}if(m.type==='telemetry')renderTelemetry(m.telemetry);if(m.type==='esp32')setEsp(m.online);if(m.type==='camera_source'){ $('#cameraSource').value=m.source;  }if(m.type==='notice')toast(m.message)};socket.onclose=()=>{setFaceVerification(false);setTimeout(connect,2000)}}
function draw(m){const img=$('#video');img.src=m.image;$('#videoEmpty').classList.add('hidden');$('#fps').textContent=`${m.fps} FPS`;let c=$('#overlay'),r=img.getBoundingClientRect(),d=devicePixelRatio||1;c.width=r.width*d;c.height=r.height*d;let g=c.getContext('2d');g.scale(d,d);let iw=img.naturalWidth,ih=img.naturalHeight;if(!iw||!ih)return;let scale=Math.min(r.width/iw,r.height/ih),ox=(r.width-iw*scale)/2,oy=(r.height-ih*scale)/2;g.font='12px DM Mono';for(let b of m.boxes||[]){let [x1,y1,x2,y2]=b.box.map(v=>v*scale),color=b.kind==='known'?'#43e1d1':b.kind==='spoof'?'#ff6476':'#f4c85a';g.strokeStyle=color;g.lineWidth=2;g.strokeRect(ox+x1,oy+y1,x2-x1,y2-y1);let label=`${b.label} · ${(b.face_score||0).toFixed(2)}${b.spoof_score==null?'':` · Real ${b.spoof_score.toFixed(2)}`}`;g.fillStyle=color;let tw=g.measureText(label).width;g.fillRect(ox+x1,Math.max(0,oy+y1-21),tw+12,20);g.fillStyle='#07111b';g.fillText(label,ox+x1+6,Math.max(14,oy+y1-7))}renderTelemetry(m.telemetry)}
function renderModels(models={}){$('#models').innerHTML=Object.entries(models).map(([n,s])=>`<span class="model-badge ${s.includes('Bypass')||s.includes('Thiếu')?'bypass':''}"><i></i>${n}: ${s}</span>`).join('')}
function setLock(locked){$('#lockLabel').textContent=locked===null?'CHƯA XÁC NHẬN':locked?'ĐANG KHÓA':'ĐÃ MỞ KHÓA';$('#lockIcon').className='lock-icon '+(locked?'locked':'open');$('#lockIcon').innerHTML=`<i data-lucide="${locked?'lock-keyhole':'lock-keyhole-open'}"></i>`;if(window.lucide)lucide.createIcons();$('#unlockProgress').style.width=locked===false?'100%':'0'}function setEsp(on){$('#espDot').className='dot '+(on?'online':'offline');$('#espStatus').textContent=on?'ESP32 trực tuyến':'ESP32 ngoại tuyến'}function renderTelemetry(t={}){const door={closed:'Đóng',open:'Mở'}[t.door]||'—',latch={locked:'Khóa',released:'Đã nhả',locking:'Đang khóa',releasing:'Đang nhả'}[t.latch]||'—';$('#telemetry').textContent=`Cảm biến cửa ${door} · Chốt ${latch} · Camera ${t.camera_online?'đã kết nối':'chưa kết nối'} · Wi-Fi ${t.rssi??'—'} dBm`}
function setFaceVerification(active) {
    $('#faceVerification').classList.toggle('hidden', !active);
}

const eventIds = new Set();
function addEvent(entry, prepend = false) {
    if (entry.id != null) {
        if (eventIds.has(entry.id)) return;
        eventIds.add(entry.id);
    }
    const list = $('#events');
    const result = entry.result || 'Sự kiện';
    const row = document.createElement('div');
    row.className = 'event';

    const thumb = document.createElement('div');
    thumb.className = 'event-thumb';
    const showPlaceholder = () => {
        thumb.textContent = 'Không có ảnh';
    };
    if (entry.image_path) {
        const image = document.createElement('img');
        image.alt = 'Ảnh camera tại thời điểm sự kiện';
        image.loading = 'lazy';
        image.onerror = showPlaceholder;
        image.src = '/static/' + entry.image_path;
        thumb.append(image);
    } else {
        showPlaceholder();
    }

    const details = document.createElement('div');
    const name = document.createElement('b');
    name.textContent = entry.display_name || entry.user || 'Hệ thống';
    const summary = document.createElement('small');
    summary.textContent = result + ' · ' + new Date(entry.timestamp || Date.now()).toLocaleTimeString('vi-VN');
    const scores = [];
    if (entry.face_score != null) scores.push('Face ' + Number(entry.face_score).toFixed(2));
    if (entry.spoof_score != null) scores.push('Real ' + Number(entry.spoof_score).toFixed(2));
    if (scores.length) summary.append(document.createElement('br'), scores.join(' · '));
    details.append(name, summary);

    const tag = document.createElement('span');
    tag.className = 'tag';
    if (result.startsWith('Hết thời gian')) tag.classList.add('timeout');
    else if (result.includes('giả mạo')) tag.classList.add('bad');
    else if (result.startsWith('Từ chối') || result.startsWith('Chưa xác nhận')) tag.classList.add('warn');
    tag.textContent = result;
    row.append(thumb, details, tag);
    if (prepend) list.prepend(row);
    else list.append(row);
    $('#eventCount').textContent = list.children.length + ' sự kiện';
}
async function loadData(){try{let s=await api('/api/status');renderModels(s.models);setEnrollmentMode(s.enrollment_active);setLock(s.locked);$('#cameraSource').value=s.camera_source;$('#mode').value=s.mode;let t=s.thresholds;for(const [id,key] of [['faceThreshold','face_threshold'],['spoofThreshold','spoof_threshold'],['voiceThreshold','voice_threshold'],['unlockDuration','unlock_duration']]){if(t[key]!=null)$('#'+id).value=t[key];updateOutput($('#'+id))}setEsp(s.telemetry.online);renderTelemetry(s.telemetry);let ev=await api('/api/events');ev.reverse().forEach(x=>addEvent(x,true));await loadMembers()}catch(e){toast(e.message)}}document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===b));document.querySelectorAll('.tab-content').forEach(x=>x.classList.add('hidden'));$('#tab-'+b.dataset.tab).classList.remove('hidden')});
$('#reloadModels').onclick=async()=>{try{let x=await api('/api/models/reload',{method:'POST'});renderModels(x.models);toast('Đã nạp lại trạng thái Model')}catch(e){toast(e.message)}};$('#cameraSource').onchange=async e=>{try{await api('/api/camera',{method:'POST',body:JSON.stringify({source:e.target.value})});toast('Đã đổi nguồn camera')}catch(x){toast(x.message)}};$('#mode').onchange=async e=>{try{await api('/api/mode',{method:'POST',body:JSON.stringify({mode:e.target.value})});toast('Đã cập nhật chế độ bảo mật')}catch(x){toast(x.message)}};$('#remoteUnlock').onclick=async()=>{try{await api('/api/unlock',{method:'POST'});toast('ESP32-S3 đã xử lý lệnh mở khóa')}catch(e){toast(e.message)}};$('#emergencyLock').onclick=async()=>{try{await api('/api/lock',{method:'POST'});toast('ESP32-S3 đã xử lý lệnh khóa')}catch(error){toast(error.message)}};
function updateOutput(el){let o=$('#'+el.id.replace('Threshold','Out').replace('unlockDuration','durationOut'));if(o)o.textContent=el.id==='unlockDuration'?`${el.value} giây`:Number(el.value).toFixed(2)}async function saveThresholds(){let body={face_threshold:+$('#faceThreshold').value,spoof_threshold:+$('#spoofThreshold').value,voice_threshold:+$('#voiceThreshold').value,unlock_duration:+$('#unlockDuration').value};try{await api('/api/thresholds',{method:'POST',body:JSON.stringify(body)})}catch(e){toast(e.message)}}document.querySelectorAll('.slider-group input').forEach(x=>{x.oninput=()=>{updateOutput(x);saveThresholds()}});
$('#recordVoice').onclick=async()=>{try{if(!navigator.mediaDevices)throw Error('Trình duyệt không hỗ trợ microphone');mediaStream=await navigator.mediaDevices.getUserMedia({audio:true});let ctx=new AudioContext(),src=ctx.createMediaStreamSource(mediaStream),processor=ctx.createScriptProcessor(4096,1,1),chunks=[];src.connect(processor);processor.connect(ctx.destination);processor.onaudioprocess=e=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));$('#recordVoice').textContent='Đang thu âm…';setTimeout(async()=>{processor.disconnect();src.disconnect();mediaStream.getTracks().forEach(t=>t.stop());let all=new Float32Array(chunks.reduce((n,x)=>n+x.length,0)),off=0;chunks.forEach(c=>{all.set(c,off);off+=c.length});try{let res=await api('/api/verify-voice',{method:'POST',body:JSON.stringify({samples:Array.from(all),sample_rate:ctx.sampleRate})});toast(res.ok?`Xác thực giọng nói đạt (${res.score.toFixed(2)})`:`Không khớp giọng nói (${(res.score||0).toFixed(2)})`)}catch(x){toast(x.message)}$('#recordVoice').textContent='Thu âm xác thực 3s';ctx.close()},3000)}catch(e){toast(e.message)}};
if(window.lucide)lucide.createIcons();bindEnrollment();connect();loadData();
