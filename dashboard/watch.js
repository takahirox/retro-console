import {Receiver} from "./media.js";

const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const receiver = new Receiver($("stage"), $("watch-screen"), $("game-placeholder"), (status, stats) => {
  $("receiver-status").textContent = status;
  $("transfer").textContent = stats ? stats.fps.toFixed(1) + " fps · "
    + (stats.bytes / 1024).toFixed(1) + " KiB/s" : "Frame and transfer statistics unavailable";
});
const connect = () => {
  receiver.connect(token);
  $("connect").textContent = "Disconnect";
};
if (token) connect();
else {
  $("receiver-status").textContent = "Open the viewing URL from the dashboard";
  $("connect").disabled = true;
}
$("connect").onclick = () => {
  if (receiver.request) {
    receiver.disconnect();
    $("connect").textContent = "Connect";
  } else connect();
};
$("speaker").onclick = async () => {
  try {
    await receiver.toggleAudio();
    $("speaker").textContent = receiver.muted ? "Unmute" : "Mute";
  } catch (error) {
    $("output").textContent = error.message;
  }
};
setInterval(() => {
  const level = receiver.audioLevel();
  $("output").textContent = level === null ? "Audio output disabled"
    : "Output " + (level * 100).toFixed(1) + "% RMS" + (receiver.muted ? " · Muted" : "");
}, 150);
