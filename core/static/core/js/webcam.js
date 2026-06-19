(function () {
  const video = document.getElementById('camera');
  const canvas = document.getElementById('snapshot');
  const button = document.getElementById('capturePhoto');
  const status = document.getElementById('captureStatus');

  if (!video || !canvas || !button) return;

  navigator.mediaDevices.getUserMedia({ video: true, audio: false })
    .then((stream) => {
      video.srcObject = stream;
    })
    .catch(() => {
      status.textContent = 'Camera permission is required for receptionist verification.';
    });

  button.addEventListener('click', function () {
    canvas.width = video.videoWidth || 640;
    canvas.height = video.videoHeight || 480;
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    const payload = new FormData();
    payload.append('image_data', canvas.toDataURL('image/jpeg', 0.82));
    fetch(button.dataset.url, {
      method: 'POST',
      headers: { 'X-CSRFToken': button.dataset.csrf },
      body: payload
    }).then((response) => response.json())
      .then((data) => {
        status.textContent = data.ok ? 'Live photo captured.' : (data.error || 'Capture failed.');
        if (data.ok) window.location.reload();
      })
      .catch(() => {
        status.textContent = 'Capture failed.';
      });
  });
}());
