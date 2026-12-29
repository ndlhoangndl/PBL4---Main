const $=s=>document.querySelector(s), api=async(url,opt={})=>{const r=await fetch(url,{...opt,headers:{...(opt.body instanceof FormData?{}:{'Content-Type':'application/json'}),...(opt.headers||{})}});let x=await r.json().catch(()=>({}));if(!r.ok)throw Error(x.detail||'Yêu cầu thất bại');return x};let socket,recorder,mediaStream,toastTimer,faceVideoCapture=null,lastLiveFrameAt=0,lastLiveKnownUser=null;
function toast(s){const e=$('#toast');e.textContent=s;e.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>e.classList.remove('show'),2800)}
function connect() {
  socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    switch (message.type) {
      case 'frame': draw(message); break;
      case 'status':
        renderModels(message.models);
        renderDoorStatus(message);
        if (message.telemetry) renderTelemetry(message.telemetry);
        renderVoiceState(message);
        break;
      case 'event': addEvent(message, true); break;
      case 'lock': setLock(message.locked); break;
      case 'mode':
        renderVoiceState(message);
        if (message.source === 'hardware') toast('Đã đổi chế độ bằng nút trên cửa.');
        break;
      case 'voice_status': renderVoiceState(message); break;
      case 'telemetry':
        renderTelemetry(message.telemetry);
        renderDoorStatus(message);
        break;
      case 'esp32': setEsp(message.online); break;
      case 'camera_source':
        $('#cameraSource').value = message.source;
        if (message.url) $('#camUrl').value = message.url;
        break;
      case 'notice': toast(message.message); break;
    }
  };
  socket.onclose = () => setTimeout(connect, 2000);
}
const FACE_VIDEO_RECORD_MS = 10000;
const faceCaptureSteps = Array.from(document.querySelectorAll('#faceCaptureSteps span'));
const faceCaptureGuidance = [
  { pose: 'front', end: 4000, text: 'Nhìn thẳng vào camera và giữ yên.' },
  { pose: 'left', end: 7000, text: 'Xoay nhẹ sang trái rồi giữ yên.' },
  { pose: 'right', end: FACE_VIDEO_RECORD_MS, text: 'Xoay nhẹ sang phải rồi giữ yên.' },
];
let facePreviewTimeout;
const enrollmentForm = $('#enrollForm');
const enrollmentMemberSelect = $('#enrollMember');
let enrollmentMembers = new Map();
let memberListRequest = 0;
let facePhotoUploading = false;

function isAppendingFace() {
  return enrollmentForm.elements.enrollment_mode.value === 'append';
}

function syncEnrollmentControls() {
  const append = isAppendingFace();
  const busy = Boolean(faceVideoCapture || facePhotoUploading);
  const hasTarget = enrollmentMembers.has(enrollmentMemberSelect.value);
  $('#enrollExistingFields').classList.toggle('hidden', !append);
  const newFields = $('#enrollNewFields');
  newFields.classList.toggle('hidden', append);
  newFields.disabled = append || busy;
  enrollmentMemberSelect.disabled = !append || busy || enrollmentMembers.size === 0;
  for (const input of enrollmentForm.elements.enrollment_mode) input.disabled = busy;
  enrollmentForm.elements.image.disabled = busy;
  $('#cameraSource').disabled = Boolean(faceVideoCapture);
  const record = $('#currentFaceSample');
  record.disabled = busy || (append && !hasTarget);
  record.textContent = append ? 'Quay 10 giây để bổ sung' : 'Bắt đầu quét';
  $('#cancelFaceVideo').textContent = append ? 'Hủy quay' : 'Hủy quét';
  $('#facePreview').classList.toggle('guided-scan', !append);
  $('#faceCaptureMeter').setAttribute('aria-label', append ? 'Thời gian đã quay' : 'Tiến độ lấy mẫu khuôn mặt');
  const upload = $('#submitEnrollmentPhoto');
  upload.disabled = record.disabled;
  upload.textContent = append ? 'Bổ sung từ ảnh tải lên' : 'Đăng ký từ ảnh tải lên';
  $('#members').querySelectorAll('button').forEach(button => { button.disabled = busy; });
}

function showEnrollmentStatus(message, result = '') {
  const progress = $('#faceVideoProgress');
  progress.textContent = message;
  progress.dataset.result = result;
}

function resetEnrollmentStatus() {
  $('#faceCaptureMeter').max = isAppendingFace() ? FACE_VIDEO_RECORD_MS / 1000 : 1;
  $('#faceCaptureMeter').value = 0;
  $('#facePreview').style.removeProperty('--scan-progress');
  faceCaptureSteps.forEach(item => item.removeAttribute('data-complete'));
  showEnrollmentStatus(isAppendingFace()
    ? 'Để một người trong khung. Canh mặt vào hình bầu dục và chiếu sáng đều từ phía trước.'
    : 'Đưa mặt vào vòng quét. Mỗi góc sẽ được tự động xác nhận khi đủ mẫu rõ.');
}

function enrollmentTarget() {
  if (isAppendingFace()) {
    const member = enrollmentMembers.get(enrollmentMemberSelect.value);
    if (!member) throw Error('Chọn thành viên cần bổ sung.');
    return { user_id: member.user_id, display_name: member.display_name, allow_same_user: true };
  }
  const userId = enrollmentForm.elements.user_id.value.trim();
  if (!userId) throw Error('Nhập mã thành viên.');
  if (enrollmentMembers.has(userId)) {
    throw Error('Mã này đã có. Chọn “Bổ sung khuôn mặt” để thêm mẫu cho thành viên.');
  }
  return { user_id: userId, display_name: enrollmentForm.elements.display_name.value.trim(), allow_same_user: false };
}

function updateFacePreview(image) {
  const preview = $('#facePreviewImage');
  clearTimeout(facePreviewTimeout);
  if (image) {
    preview.src = image;
    preview.classList.remove('hidden');
    $('#facePreviewEmpty').classList.add('hidden');
    facePreviewTimeout = setTimeout(() => updateFacePreview(null), 3000);
  } else {
    preview.classList.add('hidden');
    $('#facePreviewEmpty').classList.remove('hidden');
  }
}

$('#facePreviewImage').onload = ({ currentTarget: image }) => {
  if (!image.naturalHeight) return;
  const aspect = `${image.naturalWidth} / ${image.naturalHeight}`;
  const style = $('#facePreview').style;
  if (style.getPropertyValue('--enroll-camera-aspect') !== aspect) {
    style.setProperty('--enroll-camera-aspect', aspect);
  }
};

function draw(m) {
  const boxes = faceVideoCapture ? [] : m.boxes || [];
  lastLiveFrameAt = Date.now();
  lastLiveKnownUser = boxes.find(box => box.user)?.user || null;

  const img = $('#video');
  img.src = m.image;
  if (!$('#tab-enroll').classList.contains('hidden')) updateFacePreview(m.image);
  $('#videoEmpty').classList.add('hidden');
  $('#fps').textContent = `${m.fps} FPS`;
  const canvas = $('#overlay');
  const rect = img.getBoundingClientRect();
  const pixelRatio = devicePixelRatio || 1;
  canvas.width = rect.width * pixelRatio;
  canvas.height = rect.height * pixelRatio;
  if (!img.naturalWidth || !img.naturalHeight) return;

  const ctx = canvas.getContext('2d');
  ctx.scale(pixelRatio, pixelRatio);
  ctx.font = '12px DM Mono';
  const scale = Math.min(rect.width / img.naturalWidth, rect.height / img.naturalHeight);
  const offsetX = (rect.width - img.naturalWidth * scale) / 2;
  const offsetY = (rect.height - img.naturalHeight * scale) / 2;
  const colors = { known: '#43e1d1', spoof: '#ff6476', unknown: '#f4c85a' };
  function drawLabel(text, color, x, y) {
    const width = ctx.measureText(text).width + 12;
    const left = Math.max(0, Math.min(x, rect.width - width));
    const top = Math.max(0, y);
    ctx.fillStyle = color;
    ctx.fillRect(left, top, width, 20);
    ctx.fillStyle = '#07111b';
    ctx.fillText(text, left + 6, top + 14);
  }

  if (m.face_mode && !faceVideoCapture && !boxes.length) {
    drawLabel('Chưa nhận diện được', colors.unknown, offsetX + 8, offsetY + 8);
  }
  for (const face of boxes) {
    const [x1, y1, x2, y2] = face.box.map(value => value * scale);
    const label = face.kind === 'known'
      ? `${face.label || face.user} · Khớp ${(face.face_score || 0).toFixed(2)}`
      : face.label || 'Chưa nhận diện được';
    const color = colors[face.kind] || colors.unknown;
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.strokeRect(offsetX + x1, offsetY + y1, x2 - x1, y2 - y1);
    drawLabel(label, color, offsetX + x1, offsetY + y1 - 21);
  }
  renderTelemetry(m.telemetry);
}
function renderModels(models={}){const names={'Model 1':'Phát hiện khuôn mặt','Model 2':'Nhận diện thành viên','Model 3':'Chống giả mạo','Model 4':'Nhận dạng giọng nói'};$('#models').innerHTML=Object.entries(models).map(([n,s])=>`<span class="model-badge ${s.includes('Bypass')||s.includes('Thiếu')||s.includes('Lỗi')?'bypass':''}"><i></i>${names[n]||n}: ${s.replace(/^Whisper · /,'')}</span>`).join('')}
let voiceMode = 'FACE_ONLY';
let voiceChallenge = null;
let voiceDeadline = 0;
let lastVoiceReport = 0;
let voiceActionInFlight = false;

function setVoiceText(selector, value) {
  const element = $(selector);
  if (element.textContent !== value) element.textContent = value;
}

function renderVoiceState({mode, voice_challenge: challenge}) {
  if (!mode) return;
  if (challenge && challenge.reported_at_ms < lastVoiceReport) return;
  voiceMode = mode;
  $('#mode').value = mode;
  voiceChallenge = challenge?.code && Number.isFinite(challenge.remaining_ms) ? challenge : null;
  if (voiceChallenge) {
    lastVoiceReport = voiceChallenge.reported_at_ms;
    voiceDeadline = performance.now() + voiceChallenge.remaining_ms;
  }
  setVoiceText('#voiceCode', voiceChallenge?.code || '------');
  let hint = 'Bấm nút xanh để chuyển sang đọc mã.';
  if (!voiceChallenge) hint = 'Máy chủ chưa gửi mã 5 phút. Hãy khởi động lại SmartDoor.';
  else if (mode === 'VOICE_CODE') hint = 'Đọc khi web báo đang thu. Để thu lại, bấm Thu lại hoặc giữ nút xanh rồi bấm nút đỏ.';
  setVoiceText('#voiceHint', hint);
  updateVoiceDisplay();
}

function updateVoiceDisplay() {
  const remaining = Math.max(0, Math.ceil((voiceDeadline - performance.now()) / 1000));
  const time = [Math.floor(remaining / 60), remaining % 60].map(value => String(value).padStart(2, '0')).join(':');
  setVoiceText('#voiceCountdown', voiceChallenge ? time : '--:--');

  const phases = {
    preparing: 'Micro cửa đang chuẩn bị…',
    recording: 'Đang thu. Hãy đọc mã.',
    checking: 'Đang kiểm tra mã đã đọc…',
    unlocking: 'Đang chờ ESP xác nhận mở chốt…',
  };
  let status = '';
  if (voiceMode === 'VOICE_CODE' && voiceChallenge) {
    if (doorLockoutUntil > performance.now()) status = 'Đang khóa tạm. Chờ hết thời gian rồi thử lại.';
    else status = phases[voiceChallenge?.mic_state] || voiceChallenge?.message || 'Sẵn sàng thu.';
  }
  const buttonsBusy = voiceActionInFlight || !voiceChallenge || Boolean(voiceChallenge.mic_state) ||
    doorLockoutUntil > performance.now();
  $('#renewVoiceCode').disabled = buttonsBusy;
  $('#retryVoiceCapture').disabled = buttonsBusy || voiceMode !== 'VOICE_CODE';

  const statusNode = $('#voiceCaptureStatus');
  statusNode.classList.toggle('hidden', !status);
  setVoiceText('#voiceCaptureStatus', status);
}

let doorLockoutUntil = 0;
let firmwareReportsDoor = false;
let displayedDoorLock;

function setLock(locked) {
  if (displayedDoorLock === locked) return;
  displayedDoorLock = locked;
  const icon = $('#lockIcon');
  const known = typeof locked === 'boolean';
  $('#lockLabel').textContent = known ? (locked ? 'ĐANG KHÓA' : 'ĐÃ MỞ KHÓA') : 'CHƯA RÕ TRẠNG THÁI CHỐT';
  icon.className = 'lock-icon ' + (known ? (locked ? 'locked' : 'open') : 'unknown');
  icon.innerHTML = `<i data-lucide="${known ? (locked ? 'lock-keyhole' : 'lock-keyhole-open') : 'circle-help'}"></i>`;
  if (window.lucide) lucide.createIcons();
  $('#unlockProgress').style.width = locked === false ? '100%' : '0%';
}

function updateLockoutDisplay() {
  const seconds = Math.max(0, Math.ceil((doorLockoutUntil - performance.now()) / 1000));
  const warning = $('#doorLockout');
  const text = seconds ? `Khóa tạm · còn ${seconds} giây` : '';
  if (warning.textContent !== text) warning.textContent = text;
  warning.classList.toggle('hidden', !seconds);
  $('#remoteUnlock').disabled = Boolean(seconds);
  updateVoiceDisplay();
}

function renderDoorStatus(message) {
  if ('locked' in message) setLock(message.locked);
  if ('door_reporting' in message) {
    firmwareReportsDoor = message.door_reporting;
    const duration = $('#unlockDuration');
    duration.disabled = firmwareReportsDoor;
    $('#doorTimingHint').classList.toggle('hidden', !firmwareReportsDoor);
    if (firmwareReportsDoor) {
      duration.value = 10;
      updateOutput(duration);
    }
  }
  if (Number.isFinite(message.lockout_remaining_ms)) {
    doorLockoutUntil = performance.now() + message.lockout_remaining_ms;
    updateLockoutDisplay();
  }
}

function setEsp(on){$('#espDot').className='dot '+(on?'online':'offline');$('#espStatus').textContent=on?'Thiết bị cửa đang kết nối':'Thiết bị cửa ngoại tuyến'}function renderTelemetry(t={}){const states={open:'Đang mở',OPEN:'Đang mở',closed:'Đang đóng',CLOSED:'Đang đóng',unknown:'Chưa có dữ liệu'};$('#telemetry').textContent=`Trạng thái cửa: ${states[t.door]||t.door||'Chưa có dữ liệu'}`}
const eventIcons = new Map([
  ['Mở cửa từ xa', ['door-open', '🚪', 'open']],
  ['Mở cửa thành công', ['key-round', '🔑', 'open']],
  ['Từ chối mã đọc', ['mic-off', '🎙', 'warn']],
  ['Chặn giả mạo', ['shield-alert', '⚠', 'bad']],
  ['Chưa nhận diện được', ['scan-face', '◉', 'warn']],
]);
let eventIconsQueued = false;

function eventThumbnail(result, imagePath) {
  const [iconName, symbol, tone] = eventIcons.get(result) || ['history', '◷', 'neutral'];
  const thumbnail = document.createElement('div');
  thumbnail.className = `event-thumbnail ${tone}`;
  const icon = document.createElement('i');
  icon.setAttribute('data-lucide', iconName);
  icon.setAttribute('aria-hidden', 'true');
  const fallback = document.createElement('span');
  fallback.className = 'event-thumbnail-symbol';
  fallback.setAttribute('aria-hidden', 'true');
  fallback.textContent = symbol;
  thumbnail.append(icon, fallback);

  if (imagePath) {
    const image = document.createElement('img');
    image.alt = 'Ảnh ghi nhận sự kiện';
    image.loading = 'lazy';
    image.addEventListener('error', () => image.remove(), {once: true});
    image.src = `/static/${imagePath}`;
    thumbnail.append(image);
  }
  return thumbnail;
}

function addEvent(event, prepend = false) {
  const list = $('#events');
  const result = event.result || 'Sự kiện';
  const row = document.createElement('div');
  row.className = 'event';
  const thumbnail = eventThumbnail(result, event.image_path);

  const details = document.createElement('div');
  const user = document.createElement('b');
  user.textContent = event.user || 'Hệ thống';
  const stamp = document.createElement('small');
  stamp.textContent = `${result} · ${new Date(event.timestamp || Date.now()).toLocaleTimeString('vi-VN')}`;
  details.append(user, stamp);

  const tag = document.createElement('span');
  tag.className = 'tag';
  tag.textContent = result;
  if (result.includes('giả')) tag.classList.add('bad');
  else if (result === 'Chưa nhận diện được' || result.includes('Từ chối')) tag.classList.add('warn');
  row.append(thumbnail, details, tag);
  if (prepend) list.prepend(row);
  else list.append(row);
  $('#eventCount').textContent = `${list.children.length} sự kiện`;
  if (window.lucide && !eventIconsQueued) {
    eventIconsQueued = true;
    queueMicrotask(() => {
      eventIconsQueued = false;
      lucide.createIcons();
    });
  }
}
async function loadData(){try{let s=await api('/api/status');renderModels(s.models);setLock(s.locked);$('#cameraSource').value=s.camera_source;renderVoiceState(s);$('#camUrl').value=s.camera_url;let t=s.thresholds;for(const [id,key] of [['faceThreshold','face_threshold'],['spoofThreshold','spoof_threshold'],['unlockDuration','unlock_duration']]){if(t[key]!=null)$('#'+id).value=t[key];updateOutput($('#'+id))}setEsp(s.telemetry.online);renderTelemetry(s.telemetry);renderDoorStatus(s);let ev=await api('/api/events');ev.reverse().forEach(x=>addEvent(x,true));}catch(e){toast(e.message)}}

async function loadMembers() {
  const request = ++memberListRequest;
  const list = $('#members');
  let members;
  try {
    members = await api('/api/members');
  } catch {
    if (request !== memberListRequest) return;
    if (!enrollmentMembers.size) {
      enrollmentMemberSelect.options[0].textContent = 'Không tải được danh sách thành viên';
    }
    toast('Không tải được danh sách thành viên.');
    return;
  }
  if (request !== memberListRequest) return;
  const previous = enrollmentMemberSelect.value;
  enrollmentMembers = new Map(members.map(member => [member.user_id, member]));
  const placeholder = new Option(members.length ? 'Chọn thành viên' : 'Chưa có thành viên', '');
  placeholder.disabled = true;
  enrollmentMemberSelect.replaceChildren(placeholder);

  const rows = document.createDocumentFragment();
  for (const member of members) {
    const name = member.display_name || member.user_id;
    const label = name === member.user_id ? name : `${name} · ${member.user_id}`;
    enrollmentMemberSelect.add(new Option(label, member.user_id));
    const row = document.createElement('div');
    row.className = 'member';
    const text = document.createElement('span');
    text.textContent = label;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.dataset.del = member.user_id;
    remove.textContent = 'Xóa';
    row.append(text, remove);
    rows.append(row);
  }
  if (!members.length) {
    const empty = document.createElement('small');
    empty.className = 'hint';
    empty.textContent = 'Chưa có thành viên';
    rows.append(empty);
  }
  enrollmentMemberSelect.value = enrollmentMembers.has(previous) ? previous : '';
  list.replaceChildren(rows);
  syncEnrollmentControls();
}
document.querySelectorAll('.tab').forEach(button => button.onclick = () => {
  document.querySelectorAll('.tab').forEach(tab => tab.classList.toggle('active', tab === button));
  document.querySelectorAll('.tab-content').forEach(panel => panel.classList.add('hidden'));
  $('#tab-' + button.dataset.tab).classList.remove('hidden');
  if (button.dataset.tab === 'enroll') {
    updateFacePreview(Date.now() - lastLiveFrameAt <= 3000 ? $('#video').getAttribute('src') : null);
    if (!faceVideoCapture && !facePhotoUploading) loadMembers();
  }
});
$('#reloadModels').onclick=async()=>{try{let x=await api('/api/models/reload',{method:'POST'});renderModels(x.models);toast('Đã cập nhật trạng thái hệ thống')}catch(e){toast(e.message)}};$('#cameraSource').onchange=async e=>{try{await api('/api/camera',{method:'POST',body:JSON.stringify({source:e.target.value,url:$('#camUrl').value})});toast('Đã đổi nguồn camera')}catch(x){toast(x.message)}};$('#camUrl').onchange=()=>$('#cameraSource').dispatchEvent(new Event('change'));$('#mode').onchange = async event => {
  try {
    const result = await api('/api/mode', {method: 'POST', body: JSON.stringify({mode: event.target.value})});
    renderVoiceState(result);
  } catch (error) {
    event.target.value = voiceMode;
    toast(error.message);
  }
};
async function runVoiceAction(button, path) {
  if (button.disabled) return;
  voiceActionInFlight = true;
  updateVoiceDisplay();
  try {
    renderVoiceState(await api(path, {method: 'POST', body: '{}'}));
  } catch (error) {
    toast(error.message === 'Not Found' ? 'Hãy khởi động lại SmartDoor để dùng nút mới.' : error.message);
  } finally {
    voiceActionInFlight = false;
    updateVoiceDisplay();
  }
}

$('#renewVoiceCode').onclick = event => runVoiceAction(event.currentTarget, '/api/voice/code/renew');
$('#retryVoiceCapture').onclick = event => runVoiceAction(event.currentTarget, '/api/voice/capture');
$('#remoteUnlock').onclick = async () => {
  try {
    await api('/api/unlock', {method: 'POST'});
    toast(firmwareReportsDoor ? 'Đã mở chốt.' : 'Đã gửi lệnh mở khóa');
  } catch (error) {
    toast(error.message);
  }
};
$('#emergencyLock').onclick = async () => {
  try {
    await api('/api/lock', {method: 'POST'});
    toast('Đã khóa chốt.');
  } catch (error) {
    toast(error.message);
  }
};
function updateOutput(el){let o=$('#'+el.id.replace('Threshold','Out').replace('unlockDuration','durationOut'));if(o)o.textContent=el.id==='unlockDuration'?`${el.value} giây`:Number(el.value).toFixed(2)}async function saveThresholds(){let body={face_threshold:+$('#faceThreshold').value,spoof_threshold:+$('#spoofThreshold').value, unlock_duration:+$('#unlockDuration').value};try{await api('/api/thresholds',{method:'POST',body:JSON.stringify(body)})}catch(e){toast(e.message)}}document.querySelectorAll('.slider-group input').forEach(x=>{x.oninput=()=>{updateOutput(x);saveThresholds()}});
for (const input of enrollmentForm.elements.enrollment_mode) {
  input.onchange = () => {
    enrollmentForm.elements.image.value = '';
    resetEnrollmentStatus();
    syncEnrollmentControls();
  };
}
enrollmentMemberSelect.onchange = () => {
  enrollmentForm.elements.image.value = '';
  resetEnrollmentStatus();
  syncEnrollmentControls();
};

enrollmentForm.onsubmit = async event => {
  event.preventDefault();
  if (faceVideoCapture || facePhotoUploading) return;
  const image = enrollmentForm.elements.image;
  if (!image.files[0]) return;
  try {
    const target = enrollmentTarget();
    const body = new FormData();
    for (const [key, value] of Object.entries(target)) body.set(key, String(value));
    body.set('image', image.files[0]);
    facePhotoUploading = true;
    syncEnrollmentControls();
    showEnrollmentStatus('Đang xử lý ảnh…');
    const result = await api('/api/enroll/face', {method: 'POST', body});
    const memberName = target.display_name || target.user_id;
    showEnrollmentStatus(`Đã lưu 1 mẫu cho ${memberName}. Tổng cộng ${result.samples} mẫu.`, 'success');
    image.value = '';
    if (!target.allow_same_user) {
      enrollmentForm.elements.user_id.value = '';
      enrollmentForm.elements.display_name.value = '';
    }
    await loadMembers();
  } catch (error) {
    showEnrollmentStatus(error.message, 'error');
  } finally {
    facePhotoUploading = false;
    syncEnrollmentControls();
  }
};

$('#members').onclick = async event => {
  const id = event.target.dataset.del;
  if (!id || faceVideoCapture || facePhotoUploading || !confirm(`Xóa thành viên ${id}?`)) return;
  try {
    await api('/api/members/' + encodeURIComponent(id), {method: 'DELETE'});
    await loadMembers();
  } catch (error) {
    toast(error.message);
  }
};

function setFaceCaptureStep(step, markComplete = false) {
  faceCaptureSteps.forEach((item, index) => {
    if (index === step) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
    item.toggleAttribute('data-complete', markComplete && index < step);
  });
}

function startFaceRecordingCountdown(captureBadge) {
  const startedAt = performance.now();
  let previousStep;
  function updateCountdown() {
    const elapsed = Math.min(FACE_VIDEO_RECORD_MS, performance.now() - startedAt);
    $('#faceCaptureMeter').value = elapsed / 1000;
    captureBadge.textContent = `${Math.ceil((FACE_VIDEO_RECORD_MS - elapsed) / 1000)} giây`;
    const step = faceCaptureGuidance.findIndex(guidance => elapsed < guidance.end);
    if (step === previousStep) return;
    previousStep = step;
    setFaceCaptureStep(step);
    showEnrollmentStatus(step < 0 ? 'Đang chọn những khung rõ nhất…' : faceCaptureGuidance[step].text);
    if (step < 0) {
      $('#cancelFaceVideo').classList.add('hidden');
      captureBadge.classList.add('hidden');
      $('#facePreview').classList.remove('recording');
    }
  }
  updateCountdown();
  return setInterval(updateCountdown, 250);
}

function showFaceScanProgress(event) {
  const step = faceCaptureGuidance.findIndex(guidance => guidance.pose === event.pose);
  setFaceCaptureStep(step, true);
  const meter = $('#faceCaptureMeter');
  meter.max = event.required;
  meter.value = event.accepted;
  $('#facePreview').style.setProperty('--scan-progress', `${100 * meter.value / meter.max}%`);
  $('#faceCountdown').textContent = `Góc ${step + 1}/${faceCaptureGuidance.length}`;
  if ($('#faceVideoProgress').textContent !== event.message) showEnrollmentStatus(event.message);
}

async function readFaceScan(target, signal) {
  const response = await fetch('/api/enroll/face/scan', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(target),
    signal,
  });
  if (!response.ok) {
    if (response.status === 404) throw Error('Máy chủ SmartDoor chưa nạp luồng quét mới. Hãy khởi động lại máy chủ.');
    const error = await response.json().catch(() => ({}));
    throw Error(error.detail || 'Không bắt đầu được lượt quét.');
  }
  if (!response.body) throw Error('Trình duyệt không mở được luồng quét.');

  let pending = '';
  const decoder = new TextDecoder();
  const reader = response.body.getReader();
  try {
    while (true) {
      const {value, done} = await reader.read();
      pending += decoder.decode(value, {stream: !done});
      const lines = pending.split('\n');
      pending = lines.pop();
      if (done && pending.trim()) lines.push(pending);
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === 'progress') showFaceScanProgress(event);
        if (event.type === 'error') throw Error(event.message);
        if (event.type === 'complete') return event;
      }
      if (done) throw Error('Kết nối quét đã ngắt. Hãy thử lại.');
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

$('#currentFaceSample').onclick = async () => {
  if (faceVideoCapture || facePhotoUploading) return;
  let target;
  try {
    target = enrollmentTarget();
  } catch (error) {
    showEnrollmentStatus(error.message, 'error');
    (isAppendingFace() ? enrollmentMemberSelect : enrollmentForm.elements.user_id).focus();
    return;
  }
  if (Date.now() - lastLiveFrameAt > 3000) {
    showEnrollmentStatus('Camera chưa có hình trực tiếp. Kiểm tra nguồn camera rồi thử lại.', 'error');
    return;
  }
  if (lastLiveKnownUser && (!target.allow_same_user || lastLiveKnownUser !== target.user_id)) {
    showEnrollmentStatus(`Camera đang nhận diện mã ${lastLiveKnownUser}. Chọn đúng thành viên đang đứng trước camera để bổ sung.`, 'error');
    return;
  }

  const append = target.allow_same_user;
  const capture = new AbortController();
  faceVideoCapture = capture;
  const cancel = $('#cancelFaceVideo');
  const preview = $('#facePreview');
  const meter = $('#faceCaptureMeter');
  const badge = $('#faceCountdown');
  const canvas = $('#overlay');
  canvas.getContext('2d')?.clearRect(0, 0, canvas.width, canvas.height);
  resetEnrollmentStatus();
  cancel.classList.remove('hidden');
  badge.textContent = append ? '10 giây' : 'Góc 1/3';
  badge.classList.remove('hidden');
  preview.classList.add('recording');
  syncEnrollmentControls();

  let countdown;
  try {
    let result;
    if (append) {
      countdown = startFaceRecordingCountdown(badge);
      result = await api('/api/enroll/face/recording', {
        method: 'POST',
        body: JSON.stringify(target),
        signal: capture.signal,
      });
      clearInterval(countdown);
    } else {
      showEnrollmentStatus('Đang bắt đầu quét…');
      result = await readFaceScan(target, capture.signal);
      setFaceCaptureStep(faceCaptureGuidance.length, true);
      preview.style.setProperty('--scan-progress', '100%');
    }
    meter.value = meter.max;
    cancel.classList.add('hidden');
    badge.classList.add('hidden');
    const coverage = append && result.phases_with_samples < faceCaptureGuidance.length
      ? ` Có mẫu đạt ở ${result.phases_with_samples}/${faceCaptureGuidance.length} đoạn quay.` : '';
    const memberName = target.display_name || target.user_id;
    showEnrollmentStatus(`Đã lưu ${result.added} mẫu cho ${memberName}. Tổng cộng ${result.samples} mẫu.${coverage}`, 'success');
    await loadMembers();
  } catch (error) {
    resetEnrollmentStatus();
    showEnrollmentStatus(capture.signal.aborted ? (append ? 'Đã hủy quay.' : 'Đã hủy quét.') : error.message, 'error');
  } finally {
    clearInterval(countdown);
    faceVideoCapture = null;
    cancel.classList.add('hidden');
    badge.classList.add('hidden');
    preview.classList.remove('recording');
    faceCaptureSteps.forEach(item => item.removeAttribute('aria-current'));
    syncEnrollmentControls();
  }
};

syncEnrollmentControls();
$('#cancelFaceVideo').onclick = () => faceVideoCapture?.abort();
if(window.lucide)lucide.createIcons();connect();loadData();setInterval(updateLockoutDisplay,250);
