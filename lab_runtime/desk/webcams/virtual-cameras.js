// Virtual MediaDevices for the isolated dry-run origin.
(() => {
  const cameras = ["first", "second"].map(side => ({
    deviceId: side, kind: "videoinput", label: "Synthetic camera · " + side
  }));
  const devices = Object.assign(new EventTarget(), {
    enumerateDevices: async () => cameras,
    getUserMedia: async ({video}) => {
      const camera = cameras.find(item => item.deviceId === video?.deviceId?.exact) || cameras[0];
      const image = new Image();
      image.src = "sim/" + camera.deviceId + ".png";
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = video?.width?.exact || image.width;
      canvas.height = video?.height?.exact || image.height;
      const ctx = canvas.getContext("2d");
      const draw = () => ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      draw();
      const stream = canvas.captureStream(12);
      const timer = setInterval(() => {
        if (stream.active) draw();
        else clearInterval(timer);
      }, 80);
      return stream;
    }
  });
  Object.defineProperty(navigator, "mediaDevices", {value: devices});
})();
