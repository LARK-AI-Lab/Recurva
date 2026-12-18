(() => {
  const blue = "#263fa4";
  const tau = Math.PI * 2;
  const canvas = document.getElementById("loops");
  const ctx = canvas.getContext("2d");
  const button = document.getElementById("motion");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");

  function dot(c, x, y, r, fill = blue) {
    c.beginPath();
    c.arc(x, y, r, 0, tau);
    c.fillStyle = fill;
    c.fill();
  }

  // Interpolate between two paths with the same winding. Offsetting the
  // control points along the ribbon turns the flat curves into folds.
  function draw(time) {
    const a = 18 * Math.sin(time);
    const b = 21 * Math.cos(time);
    ctx.setTransform(2, 0, 0, 2, 0, 0);
    ctx.clearRect(0, 0, 620, 420);
    ctx.strokeStyle = blue;
    ctx.globalAlpha = 0.49;
    ctx.lineWidth = 0.95;
    ctx.setLineDash([4, 6]);
    ctx.beginPath();
    ctx.ellipse(308, 215, 306, 115, -0.45, 0, tau);
    ctx.stroke();
    ctx.setLineDash([]);

    const strands = canvas.clientWidth < 430 ? 23 : 35;
    for (let i = 0; i <= strands; i++) {
      const u = i / strands;
      const t = Math.sin(Math.PI * u);
      const blend = (start, end, bend = 0) => start + u * (end - start) + t * bend;
      ctx.globalAlpha = 0.96 - 0.33 * u;
      ctx.lineWidth = (strands === 23 ? 1.65 : 1.22) - 0.29 * u;
      ctx.beginPath();
      ctx.moveTo(blend(263, 348, 17), blend(257, 170, a));
      ctx.bezierCurveTo(
        blend(374, 457), blend(81, -52, b), blend(537, 618, 18), blend(-72, 62),
        blend(561, 478, 25), blend(113, 261)
      );
      ctx.bezierCurveTo(
        blend(585, 386, 25), blend(396, 393), blend(368, 465), blend(433, 289),
        blend(263, 348, 17), blend(257, 170, -a)
      );
      ctx.bezierCurveTo(
        blend(140, 235), blend(81, 51), blend(27, 54, -32), blend(146, 362),
        blend(46, 172, -20), blend(281, 371)
      );
      ctx.bezierCurveTo(
        blend(66, 242, -8), blend(423, 377), blend(171, 254), blend(379, 369, b),
        blend(263, 348, 17), blend(257, 170, a)
      );
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    for (const angle of [0.23, 2.63, 4.79]) {
      ctx.save();
      ctx.translate(308, 215);
      ctx.rotate(-0.45);
      dot(ctx, 306 * Math.cos(angle), 115 * Math.sin(angle), 4.5);
      ctx.restore();
    }
  }

  // Small plates for the three concepts.
  for (const sketch of document.querySelectorAll(".sketch")) {
    const c = sketch.getContext("2d");
    c.scale(2, 2);
    c.strokeStyle = blue;
    c.lineWidth = 1.35;
    switch (sketch.dataset.sketch) {
      case "layers":
        for (let i = 0; i < 4; i++) {
          c.beginPath();
          c.ellipse(41, 15 + i * 8.5, 33, 11, -0.18, 0, tau);
          c.stroke();
        }
        break;
      case "sealed":
        for (let i = 0; i < 5; i++) {
          c.beginPath();
          c.ellipse(40, 28, 34 - i * 4.6, 15 + i * 1.7, (i - 2) * 0.25, 0, tau);
          c.stroke();
        }
        dot(c, 40, 28, 4);
        break;
      case "trace":
        for (let i = 0; i < 6; i++) {
          c.beginPath();
          c.moveTo(7, 43 - i * 3);
          c.bezierCurveTo(22, 40 - i * 6, 27, 6 + i * 3, 43, 22 + i * 4);
          c.bezierCurveTo(57, 36 + i * 4, 63, 24 + i * 5, 78, 6 + i * 3);
          c.stroke();
        }
        dot(c, 7, 43, 2.8);
        dot(c, 78, 6, 2.8);
    }
  }

  let phase = 0;
  let last = 0;
  let playing = !motion.matches;
  let visible = false;
  let frame;
  function animate(now) {
    if (now - last > 50) {
      phase += Math.min(80, now - last) / 2300;
      draw(phase);
      last = now;
    }
    frame = requestAnimationFrame(animate);
  }
  function update() {
    cancelAnimationFrame(frame);
    if (playing && visible) frame = requestAnimationFrame(animate);
    button.classList.toggle("paused", !playing);
    button.title = playing ? "Pause animation" : "Play animation";
    button.setAttribute("aria-label", button.title);
  }
  draw(phase);
  new ResizeObserver(() => draw(phase)).observe(canvas);
  button.hidden = false;
  button.onclick = () => { playing = !playing; update(); };
  motion.onchange = () => { playing = !motion.matches; update(); };
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    update();
  }).observe(canvas);
})();
