const token = document.querySelector('meta[name="local-token"]').content;
const $ = (id) => document.getElementById(id);
let recorder = null;
let capture = null;
let jobId = null;
let seq = 0;
let uploadChain = Promise.resolve();
let uploadError = null;

function meetingUrl() {
  const url = new URL($('url').value);
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password) {
    throw new Error('Введите HTTPS-ссылку на встречу без логина и пароля в адресе.');
  }
  return url.href;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { 'X-Local-Token': token, ...(options.headers || {}) }
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Ошибка ${response.status}`);
  return data;
}

function status(message) { $('status').textContent = message; }

$('open').onclick = () => {
  try { window.open(meetingUrl(), '_blank', 'noopener'); }
  catch (error) { status(error.message); }
};

$('start').onclick = async () => {
  try {
    const url = meetingUrl();
    if (!navigator.mediaDevices?.getDisplayMedia || !window.MediaRecorder) {
      throw new Error('Запись вкладки не поддерживается этим браузером. Откройте страницу в Chrome.');
    }
    capture = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: true });
    const audioTracks = capture.getAudioTracks();
    if (!audioTracks.length) {
      capture.getTracks().forEach((track) => track.stop());
      capture = null;
      throw new Error('Звук вкладки не выбран. Повторите и включите «Передавать звук вкладки».');
    }
    const mimeType = ['audio/webm;codecs=opus', 'audio/webm'].find((type) => MediaRecorder.isTypeSupported(type));
    if (!mimeType) throw new Error('Браузер не умеет записывать WebM/Opus.');
    const speakers = $('speakers').value ? Number($('speakers').value) : null;
    const job = await api('/api/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url, speakers }) });
    jobId = job.id;
    seq = 0;
    uploadChain = Promise.resolve();
    uploadError = null;
    recorder = new MediaRecorder(new MediaStream(audioTracks), { mimeType });
    recorder.ondataavailable = (event) => {
      if (!event.data.size) return;
      const number = seq++;
      uploadChain = uploadChain.then(async () => {
        const body = await event.data.arrayBuffer();
        await api(`/api/jobs/${jobId}/chunks`, { method: 'POST', headers: { 'X-Chunk-Seq': String(number), 'Content-Type': 'application/octet-stream' }, body });
      }).catch((error) => { uploadError = error; throw error; });
      uploadChain.catch(() => {});
    };
    recorder.onstop = async () => {
      try {
        await uploadChain;
        if (uploadError) throw uploadError;
        await api(`/api/jobs/${jobId}/finish`, { method: 'POST', body: 'finish' });
        status('Запись сохранена. Идёт локальное распознавание и разделение голосов…');
        await pollResult(jobId);
      } catch (error) { status(error.message); }
      finally {
        capture?.getTracks().forEach((track) => track.stop());
        capture = null;
        $('start').disabled = false;
        $('stop').disabled = true;
      }
    };
    capture.getVideoTracks()[0]?.addEventListener('ended', () => {
      if (recorder?.state === 'recording') recorder.stop();
    });
    recorder.start(10000);
    $('start').disabled = true;
    $('stop').disabled = false;
    status('Идёт запись звука вкладки встречи.');
  } catch (error) {
    capture?.getTracks().forEach((track) => track.stop());
    capture = null;
    status(error.message);
  }
};

$('stop').onclick = () => {
  if (recorder?.state === 'recording') {
    status('Сохраняю последнюю часть записи…');
    recorder.stop();
  }
};

async function pollResult(id) {
  for (;;) {
    const job = await api(`/api/jobs/${id}`);
    if (job.status === 'error') throw new Error(`Обработка не удалась: ${job.error}`);
    if (job.status === 'done') {
      const lines = job.result.utterances.map((item) => `[${item.start.toFixed(1)}–${item.end.toFixed(1)}] ${item.label}: ${item.text}`);
      $('result').textContent = lines.join('\n') || 'Речь не найдена.';
      status(`Готово. Обнаружено участников: ${job.result.num_speakers}.`);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}
