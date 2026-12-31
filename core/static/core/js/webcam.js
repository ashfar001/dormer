/* Live photo at the desk. The photo is optional, so the browser is only asked
   for the camera when somebody presses the button; where it was allowed
   before, the picture is there at once. */
(function () {
  'use strict';
  const video = document.getElementById('camera');
  const canvas = document.getElementById('snapshot');
  const button = document.getElementById('capturePhoto');
  const status = document.getElementById('captureStatus');
  if (!video || !canvas || !button) return;

  function open() {
    if (!navigator.mediaDevices) {
      status.textContent = 'This browser has no camera access on this address.';
      return;
    }
    status.textContent = '';
    navigator.mediaDevices.getUserMedia({ video: true, audio: false }).then(function (stream) {
      video.srcObject = stream;
      button.lastChild.textContent = ' Take the photo';
    }).catch(function () {
      status.textContent = 'The camera could not be opened. Allow it in the browser, or go on without a photo.';
    });
  }
  function take() {
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    const payload = new FormData();
    payload.append('image_data', canvas.toDataURL('image/jpeg', 0.82));
    button.disabled = true;
    fetch(button.dataset.url, { method: 'POST', headers: { 'X-CSRFToken': button.dataset.csrf }, body: payload })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (data.ok) { window.location.reload(); return; }
        throw new Error(data.error);
      })
      .catch(function (error) {
        button.disabled = false;
        status.textContent = error.message || 'The photo was not saved. Try again.';
      });
  }
  // Without a picture from the camera there is nothing to save.
  button.addEventListener('click', function () { if (video.videoWidth) take(); else open(); });
  if (navigator.permissions) {
    navigator.permissions.query({ name: 'camera' }).then(function (answer) {
      if (answer.state === 'granted') open();
    }).catch(function () { /* the button asks */ });
  }
}());
