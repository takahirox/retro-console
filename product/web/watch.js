import {Receiver} from "./media.js";

const $ = id => document.getElementById(id);
let token = location.hash.slice(1);
const receiver = new Receiver($("stage"), $("watch-screen"), $("game-placeholder"), (status, stats) => {
  $("receiver-status").textContent = status;
  $("transfer").textContent = stats ? stats.fps.toFixed(1) + " fps · "
    + (stats.bytes / 1024).toFixed(1) + " KiB/s" : "Frame and transfer statistics unavailable";
});
const connect = () => {
  $("connect").disabled = false;
  $("access").hidden = true;
  receiver.connect(token);
  $("connect").textContent = "Disconnect";
};
window.addEventListener("hashchange", () => {
  token = location.hash.slice(1);
  if (token) connect();
});
if (token) connect();
else {
  $("receiver-status").textContent = "Enter a viewing token from the console";
  $("connect").disabled = true;
}
$("connect").onclick = () => {
  if (receiver.request) {
    receiver.disconnect();
    $("access").hidden = false;
    $("connect").textContent = "Connect";
  } else connect();
};
$("access").onsubmit = event => {
  event.preventDefault();
  token = $("token").value.trim();
  $("token").value = "";
  $("connect").disabled = false;
  connect();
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
