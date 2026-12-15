// Appended to viewer.html by live_viewer.py: follows the server's restarts and
// the camera hook. The viewer's own script declares cam, info, render, placeMarker.
(() => {
  const bar = document.getElementById("livebar");
  let gen = null, camGen = null, down = 0;
  const say = (t, err) => { bar.textContent = t; bar.style.background = err ? "#3a1414" : "#2a2410"; bar.style.color = err ? "#ff8a8a" : "#f0b43c"; };
  const ready = () => typeof info !== "undefined" && info && info.map;
  const goto = c => { cam.x = c.x; cam.y = c.y; cam.yaw = c.yaw; placeMarker(); render(); };

  // after a reload, stand where we stood
  const saved = sessionStorage.getItem("live_cam");
  if (saved) {
    sessionStorage.removeItem("live_cam");
    const c = JSON.parse(saved), wait = () => ready() ? goto(c) : setTimeout(wait, 200);
    wait();
  }

  async function poll() {
    try {
      const r = await fetch("/live", { cache: "no-store" });
      const s = await r.json();
      down = 0;
      if (gen !== null && s.gen !== gen) {
        sessionStorage.setItem("live_cam", JSON.stringify({ x: cam.x, y: cam.y, yaw: cam.yaw }));
        location.reload();
        return;
      }
      gen = s.gen;
      if (s.cam && s.cam_gen !== camGen && ready()) {
        if (!(camGen === null && saved)) goto(s.cam);
        camGen = s.cam_gen;
      } else if (!s.cam) camGen = s.cam_gen;
      if (s.err) say("live · the scene failed to build, waiting for the next edit:  " + s.err.trim().split("\n").slice(-1)[0], true);
      else say("live · " + s.scene + (s.reason ? "  ·  reloaded after " + s.reason + " changed" : "  ·  watching for edits")
        + (s.cam && s.cam.note ? "  ·  now: " + s.cam.note : ""));
    } catch (e) {
      down++;
      say(down < 3 ? "live · reloading…" : "live · restarting the scene (the light cache takes a while)…");
    }
    setTimeout(poll, 1000);
  }
  poll();
})();
