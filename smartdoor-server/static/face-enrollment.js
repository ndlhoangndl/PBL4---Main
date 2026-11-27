let faceDraft = null;
let faceBusy = false;

function reportEnrollment(message) {
    $('#enrollFeedback').textContent = message;
}

function setEnrollmentMode(active) {
    $('#enrollmentMode').classList.toggle('hidden', !active);
}

function memberAction(label, action) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.onclick = async () => {
        button.disabled = true;
        try {
            await action();
        } catch (error) {
            reportEnrollment(error.message);
        } finally {
            button.disabled = false;
        }
    };
    return button;
}

async function loadMembers() {
    const members = await api('/api/members');
    const select = $('#enrollForm').elements.member;
    const previous = select.value;
    const list = $('#members');
    select.replaceChildren(new Option('Chọn thành viên', ''));
    list.replaceChildren();
    if (!members.length) list.textContent = 'Chưa có thành viên';
    for (const member of members) {
        select.add(new Option(`${member.display_name} (${member.user_id})`, member.user_id));
        const row = document.createElement('div');
        row.className = 'member';
        const label = document.createElement('span');
        label.textContent = `${member.display_name} · ${member.samples} mẫu`;
        const actions = document.createElement('div');
        actions.className = 'lock-actions';
        if (member.samples) {
            const verify = memberAction('Kiểm tra', async () => {
                const result = await api(`/api/members/${encodeURIComponent(member.user_id)}/verify-face`, {method: 'POST'});
                const message = result.matched ? 'Nhận đúng thành viên'
                    : result.real ? 'Không khớp thành viên này' : 'Ảnh chưa qua kiểm tra chống giả mạo';
                reportEnrollment(`${member.display_name} · ${message} · Điểm ${result.score.toFixed(2)}`);
            });
            verify.className = 'verify-member';
            actions.append(verify);
        }
        actions.append(memberAction('Xóa', async () => {
            if (!confirm(`Xóa ${member.display_name} và toàn bộ mẫu khuôn mặt?`)) return;
            await api(`/api/members/${encodeURIComponent(member.user_id)}`, {method: 'DELETE'});
            if (faceDraft?.user_id === member.user_id) {
                faceDraft = null;
                renderEnrollment();
            }
            reportEnrollment('Đã xóa thành viên');
            await loadMembers();
        }));
        row.append(label, actions);
        list.append(row);
    }
    if (members.some(member => member.user_id === previous)) select.value = previous;
}

function renderEnrollment() {
    const draft = faceDraft;
    $('#enrollForm').classList.toggle('hidden', Boolean(draft));
    $('#enrollSamples').classList.toggle('hidden', !draft);
    for (const button of ['captureFace', 'uploadFace', 'cancelEnrollment', 'enrollSlot']) {
        $('#' + button).disabled = faceBusy;
    }
    const complete = draft && draft.slots.length === draft.required;
    $('#enrollReview').classList.toggle('hidden', !complete);
    $('#enrollReviewed').disabled = faceBusy;
    $('#saveEnrollment').disabled = faceBusy || !complete || !$('#enrollReviewed').checked;
    const gallery = $('#enrollPreviews');
    gallery.replaceChildren();
    if (!draft) return;
    $('#enrollProgress').textContent = `${draft.slots.length}/${draft.required} mẫu`;
    $('#enrollMember').textContent = draft.display_name;
    for (const option of $('#enrollSlot').options) {
        option.dataset.label ??= option.textContent;
        option.textContent = draft.slots.includes(Number(option.value))
            ? `${option.dataset.label} · đã chụp` : option.dataset.label;
        const sample = draft.previews[option.value];
        if (!sample) continue;
        const figure = document.createElement('figure');
        const image = document.createElement('img');
        image.src = sample.preview;
        image.alt = option.dataset.label;
        const caption = document.createElement('figcaption');
        caption.textContent = option.dataset.label;
        figure.append(image, caption);
        if (sample.warning) {
            const warning = document.createElement('small');
            warning.textContent = sample.warning;
            figure.append(warning);
        }
        gallery.append(figure);
    }
}

async function enrollmentAction(action) {
    if (faceBusy) return;
    faceBusy = true;
    $('#enrollForm button').disabled = true;
    renderEnrollment();
    reportEnrollment('Đang xử lý…');
    try {
        await action();
    } catch (error) {
        if (error.status === 404) faceDraft = null;
        reportEnrollment(error.message);
    } finally {
        faceBusy = false;
        $('#enrollForm button').disabled = false;
        renderEnrollment();
    }
}

function enrollmentUrl() {
    return `/api/enroll/face/sessions/${faceDraft.session_id}`;
}

function collectFaceSample(file) {
    return enrollmentAction(async () => {
        const slot = $('#enrollSlot');
        const body = new FormData();
        if (file) body.append('image', file);
        const draft = faceDraft;
        const result = await api(`${enrollmentUrl()}/samples/${slot.value}`, {method: 'PUT', body});
        if (faceDraft !== draft) return;
        draft.slots = result.slots;
        draft.previews[slot.value] = result;
        $('#enrollReviewed').checked = false;
        const next = Array.from(slot.options).find(option => !result.slots.includes(Number(option.value)));
        if (next) slot.value = next.value;
        reportEnrollment(next ? 'Mẫu đạt yêu cầu. Chuyển sang góc tiếp theo.' : 'Đã đủ mẫu. Xem lại và xác nhận để lưu.');
    });
}

function bindEnrollment() {
    const form = $('#enrollForm');
    function updateOperation() {
        const create = form.elements.operation.value === 'create';
        $('#newMemberField').classList.toggle('hidden', !create);
        $('#existingMemberField').classList.toggle('hidden', create);
        form.elements.display_name.disabled = !create;
        form.elements.member.disabled = create;
    }
    for (const option of form.elements.operation) option.onchange = updateOperation;
    form.onsubmit = event => {
        event.preventDefault();
        return enrollmentAction(async () => {
            const create = form.elements.operation.value === 'create';
            const payload = create
                ? {create, display_name: form.elements.display_name.value.trim()}
                : {create, user_id: form.elements.member.value};
            const draft = await api('/api/enroll/face/sessions', {
                method: 'POST', body: JSON.stringify(payload)
            });
            faceDraft = {...draft, slots: [], previews: {}};
            $('#enrollReviewed').checked = false;
            setEnrollmentMode(true);
            $('#enrollSlot').value = '0';
            reportEnrollment('Bắt đầu bằng một mẫu chính diện.');
        });
    };
    $('#captureFace').onclick = () => collectFaceSample();
    $('#enrollReviewed').onchange = renderEnrollment;
    $('#uploadFace').onchange = event => {
        const file = event.target.files[0];
        event.target.value = '';
        if (file) collectFaceSample(file);
    };
    $('#cancelEnrollment').onclick = () => enrollmentAction(async () => {
        await api(enrollmentUrl(), {method: 'DELETE'});
        faceDraft = null;
        reportEnrollment('Đã hủy phiên đăng ký');
    });
    $('#saveEnrollment').onclick = () => enrollmentAction(async () => {
        const result = await api(`${enrollmentUrl()}/save`, {method: 'POST'});
        const displayName = faceDraft.display_name;
        faceDraft = null;
        form.reset();
        updateOperation();
        reportEnrollment(`Đã lưu ${displayName} · ${result.samples} mẫu. Dùng nút Kiểm tra để thử nhận diện.`);
        await loadMembers();
    });
    setInterval(async () => {
        if (!faceDraft || faceBusy) return;
        const draft = faceDraft;
        try {
            await api(`${enrollmentUrl()}/keepalive`, {method: 'PUT'});
        } catch (error) {
            if (error.status === 404 && faceDraft === draft) {
                faceDraft = null;
                renderEnrollment();
                reportEnrollment(error.message);
            }
        }
    }, 20000);
    window.addEventListener('pagehide', () => {
        if (faceDraft) fetch(enrollmentUrl(), {method: 'DELETE', keepalive: true}).catch(() => {});
    });
    renderEnrollment();
}
