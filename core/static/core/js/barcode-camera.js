/* Reads bar codes, or QR codes, with the phone's or laptop's camera.

   BarcodeCamera.start(video, onCode, { qr: true }) -> Promise of a stop()
   function. Without qr it reads bar codes.
   Uses the browser's own reader where there is one (Android, Mac) and loads
   ZXing everywhere else (iPhone, Windows). onCode is called once per product
   shown: the same code counts again after it has left the picture. */
(function () {
  'use strict';
  const script = document.currentScript;
  const LIBRARIES = {
    ZXing: script.dataset.zxing || new URL('vendor/zxing.oned.min.js', script.src).href,
    ZXingQR: script.dataset.zxingQr || new URL('vendor/zxing.qr.min.js', script.src).href,
  };
  const FORMATS = ['ean_13', 'ean_8', 'upc_a', 'upc_e', 'code_128', 'code_39'];
  const loading = {};

  function loadLibrary(name) {
    if (window[name]) return Promise.resolve();
    loading[name] = loading[name] || new Promise(function (resolve, reject) {
      const script = document.createElement('script');
      script.src = LIBRARIES[name];
      script.onload = resolve;
      script.onerror = function () { delete loading[name]; reject(new Error('The code reader could not be loaded. Check your connection.')); };
      document.head.append(script);
    });
    return loading[name];
  }

  async function builtIn(qr) {
    if (!('BarcodeDetector' in window)) return null;
    try {
      const known = await window.BarcodeDetector.getSupportedFormats();
      const formats = (qr ? ['qr_code'] : FORMATS).filter(function (format) { return known.indexOf(format) !== -1; });
      if (formats.indexOf(qr ? 'qr_code' : 'ean_13') === -1) return null;
      const detector = new window.BarcodeDetector({ formats: formats });
      return async function (canvas) {
        const codes = await detector.detect(canvas);
        return codes.length ? codes[0].rawValue : '';
      };
    } catch (error) { return null; }
  }

  async function withLibrary(qr) {
    const name = qr ? 'ZXingQR' : 'ZXing';
    await loadLibrary(name);
    const Z = window[name];
    const F = Z.BarcodeFormat;
    const hints = new Map();
    if (!qr) hints.set(Z.DecodeHintType.POSSIBLE_FORMATS, [F.EAN_13, F.EAN_8, F.UPC_A, F.UPC_E, F.CODE_128, F.CODE_39]);
    hints.set(Z.DecodeHintType.TRY_HARDER, true);
    const reader = qr ? new Z.QRCodeReader() : new Z.MultiFormatOneDReader(hints);
    return async function (canvas) {
      const width = canvas.width, height = canvas.height;
      const rgba = canvas.getContext('2d', { willReadFrequently: true }).getImageData(0, 0, width, height).data;
      const grey = new Uint8ClampedArray(width * height);
      for (let i = 0, j = 0; j < grey.length; i += 4, j += 1) grey[j] = (rgba[i] * 77 + rgba[i + 1] * 151 + rgba[i + 2] * 28) >> 8;
      try {
        return reader.decode(new Z.BinaryBitmap(new Z.HybridBinarizer(new Z.RGBLuminanceSource(grey, width, height))), hints).getText();
      } catch (error) { return ''; } // nothing readable in this picture
    };
  }

  function explain(error) {
    if (!window.isSecureContext) return 'The camera only works on the secure (https) address of this app.';
    if (error && error.name === 'NotAllowedError') return 'The camera is blocked. Allow it for this site in your browser, then try again.';
    if (error && (error.name === 'NotFoundError' || error.name === 'OverconstrainedError')) return 'No camera was found on this device.';
    if (error && error.name === 'NotReadableError') return 'Another app is using the camera.';
    return (error && error.message) || 'The camera could not be opened.';
  }

  async function start(video, onCode, options) {
    const qr = Boolean(options && options.qr);
    let stream = null;
    let read;
    try {
      if (!navigator.mediaDevices) throw new Error('This browser cannot open the camera.');
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
      });
      read = (await builtIn(qr)) || (await withLibrary(qr));
      video.srcObject = stream;
      await video.play();
    } catch (error) {
      if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
      throw new Error(explain(error));
    }
    const canvas = document.createElement('canvas');
    let running = true;
    let candidate = '';
    let accepted = '';
    let lastSeen = 0;
    const look = async function () {
      if (!running) return;
      if (video.readyState >= 2 && video.videoWidth) {
        // Only the middle, where the frame on screen is.
        const side = Math.round(Math.min(video.videoWidth, video.videoHeight) * 0.95);
        const w = qr ? side : Math.round(video.videoWidth * 0.9), h = qr ? side : Math.round(video.videoHeight * 0.5);
        const scale = Math.min(1, 960 / w);
        canvas.width = Math.round(w * scale); canvas.height = Math.round(h * scale);
        canvas.getContext('2d', { willReadFrequently: true }).drawImage(
          video, (video.videoWidth - w) / 2, (video.videoHeight - h) / 2, w, h, 0, 0, canvas.width, canvas.height);
        let code = '';
        try { code = await read(canvas); } catch (error) { code = ''; }
        if (!running) return;
        const now = Date.now();
        if (code) {
          if (code === accepted) lastSeen = now;
          else if (code === candidate) { accepted = code; lastSeen = now; onCode(code); } // seen twice: not a misreading
          candidate = code;
        } else if (accepted && now - lastSeen > 1200) { accepted = ''; candidate = ''; }
      }
      window.setTimeout(look, 90);
    };
    look();
    return function stop() {
      running = false;
      stream.getTracks().forEach(function (track) { track.stop(); });
      video.srcObject = null;
    };
  }

  window.BarcodeCamera = { start: start };
}());
