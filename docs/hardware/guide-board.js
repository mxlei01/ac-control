// Orthographic bench model. XY and the wire paths use the PDF generator's case
// millimetres. Z is relative to the top of the mini board. The lifted parts,
// cable arcs and cutaway are illustrative. Use the PDF for the 1:1 check.
function createBoardViewer(canvas, info, board) {
  "use strict";
  const {pads, wires, cores, header, joints} = board;
  const ctx = canvas.getContext("2d");
  const ink = "#11253a", teal = "#087969", gold = "#e6c579";
  const cols = "ABCDEFGHIJ", pitch = 2.54, boardY = 17;
  const jointByHole = new Map(joints.map(joint => [joint.hole, joint]));
  const strip = id => (cols.indexOf(id[0]) < 5 ? "A-E" : "F-J") + " " + id.slice(1);
  function hole(id, z = 0) {
    const i = cols.indexOf(id[0]);
    return [(Number(id.slice(1)) - 9) * pitch, boardY + (i - 4.5 + (i < 5 ? -1 : 1)) * pitch, z];
  }

  const prompts = {
    4: "Pin 1 is at the microSD end. Leave the entire header empty during USB setup.",
    5: "Check the bare board against the PDF printed at 100%. Screen sizes vary.",
    6: "Floor cutaway. Four Pi posts, two centre mounts and four corner bosses for the lid.",
    7: "Rings show the future wire ends. Include the housing and the stripped end in each cut.",
    8: "Turn to the underside for joints 1–22. The LED flat faces row 17, on the H16 side.",
    9: "Joints 23–29. The seven wires are shown shortened. Tape each free end separately.",
    10: "The cable colours run in electrical order from the marked end. Verify the real cavity 1.",
    11: "Pin order only. Confirm the marked end before seating any contact. The two plug faces mirror each other.",
    12: "Joints 30–34. Check C12 for stray strands to the nearby 5 V and En strips.",
    13: "Power off. Teal rings mark the shared return. Check the red-ringed supply points for shorts to it.",
    14: "Floor cutaway. Keep the jumpers off the Pi. Repeat the meter checks after fastening the boards.",
    15: "Buck only. Black probe in A6 or C6, red in B11 or C11. Position with power off.",
    16: "Loaded test. Fit black to pin 6 and orange to 4. Leave five ends taped. Probe free pins 14 and 2.",
    17: "F1 belongs in the red core near pin 1. Keep the black return continuous. Stop until ratings are verified.",
    18: "Loaded retest shown. First check the empty and fitted holder and test the buck alone. Finish with all Pi wires off.",
    19: "Black in A6 or C6. Red rings show the four readings. Only move the probes with power off and rails discharged.",
    20: "Pin 1 is at the microSD end. Check continuity to spare pins 2, 17 and 14 with the breaker off.",
    21: "Two running readings. Keep the lid off. Place and move probes only with power off and rails discharged.",
  };
  const probeSeats = {
    13: [["A10", "C10", "D6", "F6", "E10"], ["C12", "J5", "A11", "A5"]],
    15: [["A6", "C6"], ["B11", "C11"]],
    19: [["A6", "C6"], ["A12", "B12", "B11", "C11", "G5", "H5", "I5", "B5", "C5"]],
    21: [["A6", "C6"], ["A12", "B12", "B11", "C11"]],
  };
  let width, height, scale, cx, cy, cos, sin, rise, tilt, yaw, pitchAngle, zoom;
  let page = 1, underside = false, showLabels = true, selected = "", panX, panY;
  let hits, callouts, traces;
  const active = new Map();

  function scene() {
    const intro = page < 3 || page === 22;
    const full = intro || page === 20 || page === 21;
    const power = page === 16 || page === 18;
    const tray = !underside && (intro || page === 6 || page === 14 || page === 21);
    const pi = !underside && (full || power || page === 4 || page === 14);
    const cable = intro || page >= 12;
    const modules = intro || page === 3 || page >= 8;
    const jumpers = intro || page >= 9;
    const pinout = !underside && [10, 11, 17].includes(page);
    const piKey = !underside && (power || page === 20);
    return {full, power, tray, pi, cable, modules, jumpers, pinout, piKey};
  }
  function installed(id, stage) {
    const joint = jointByHole.get(id);
    if (!joint) return false;
    if (joint.step === 7) return stage.cable;
    if (joint.step === 6) return stage.jumpers;
    return stage.modules;
  }
  function describe(id) {
    const joint = jointByHole.get(id);
    const core = cores.find(c => c.hole === id);
    const wire = wires.find(w => w.hole === id);
    if (wire) return id + " · Pi pin " + wire.pin + " · " + wire.signal + " · " + wire.colour + " · Cut " + wire.cut_length + " mm";
    if (core) return id + " · CN105 pin " + core.pin + " · " + core.signal + " · " + core.colour +
      " · " + core.free_length + " mm" + (core.pin === 1 ? " · F1 required before installation" : "");
    if (joint) return id + " · " + joint.what;
    const group = joints.filter(j => strip(j.hole) === strip(id) && installed(j.hole, scene()));
    return id + " · " + strip(id) + (group.length ? " · Same strip as " + group.map(j => j.hole).join(", ") : " · No joint on this strip");
  }
  function message() {
    if (selected) {
      const joint = jointByHole.get(selected);
      info.textContent = (joint ? "Joint " + joint.number + " · " : "") + describe(selected);
    } else if (underside) {
      info.textContent = "Solder side. Flip left to right, keeping A nearest you. Each strip joins five holes. Tap a joint to identify it.";
    } else {
      info.textContent = prompts[page] || "Open assembly. Select a pad, component or wire to trace its connection. Dimensions on screen are illustrative.";
    }
  }

  // Rotate around the normal, then tilt toward the viewer. Turning over the
  // board reverses X, putting row 1 on the right, as on the printed joint map.
  function project([x, y, z = 0]) {
    if (underside) x = -x;
    return [
      cx + scale * (x * cos - y * sin),
      cy - scale * ((x * sin + y * cos) * tilt + z * rise),
    ];
  }
  function fit(stage) {
    cos = Math.cos(yaw);
    sin = Math.sin(yaw);
    rise = Math.sin(pitchAngle);
    tilt = Math.cos(pitchAngle);
    let box = [-26, -3, 26, 37];
    if (stage.jumpers) box[1] = -10;
    if (stage.cable) box[2] = 34;
    if (stage.pi) box = [-34, -38, 35, 38];
    if (stage.tray) box = [-43, -42, 43, 42];
    if (stage.cable && !stage.pi) box[3] = 39;
    if (page === 4 && !underside) box = [-34, -38, 34, -5];
    if (underside) box = [-26, -3, 26, 37];
    scale = 1;
    cx = cy = 0;
    const corners = [];
    for (const x of [box[0], box[2]]) {
      for (const y of [box[1], box[3]]) {
        for (const z of [stage.tray ? -13 : stage.pi ? -5 : -2, stage.modules ? 10 : 3]) corners.push(project([x, y, z]));
      }
    }
    const left = Math.min(...corners.map(p => p[0])), right = Math.max(...corners.map(p => p[0]));
    const top = Math.min(...corners.map(p => p[1])), bottom = Math.max(...corners.map(p => p[1]));
    const space = stage.pinout || stage.piKey ? 60 : 0;
    scale = Math.max(0.1, Math.min((width - 26) / (right - left), (height - 52 - space) / (bottom - top))) * zoom;
    cx = width / 2 - scale * (left + right) / 2 + panX;
    cy = height / 2 + 10 - space / 2 - scale * (top + bottom) / 2 + panY;
  }

  function line(points, colour, weight) {
    ctx.beginPath();
    points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.strokeStyle = colour;
    ctx.lineWidth = weight;
    ctx.stroke();
  }
  function polygon(points, fill, stroke) {
    ctx.beginPath();
    points.map(project).forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 0.85;
      ctx.stroke();
    }
  }
  function label(text, [x, y], size, fill, align = "center", weight = 650) {
    ctx.font = weight + " " + size + "px system-ui, sans-serif";
    ctx.fillStyle = fill;
    ctx.textAlign = align;
    ctx.textBaseline = "middle";
    ctx.fillText(text, x, y);
  }
  function ellipse([x, y], rx, ry, fill, stroke, weight = 1) {
    ctx.beginPath();
    ctx.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = weight;
      ctx.stroke();
    }
  }
  function disk(point, radius, fill, stroke) {
    ellipse(project(point), radius * scale, radius * scale * tilt, fill, stroke);
  }
  function base(x, y, z, w, h, thickness, face, edge, cut = 0.12) {
    const x0 = x - w / 2, x1 = x + w / 2, y0 = y - h / 2, y1 = y + h / 2;
    const outline = [[x0 + cut, y0], [x1 - cut, y0], [x1, y0 + cut], [x1, y1 - cut],
      [x1 - cut, y1], [x0 + cut, y1], [x0, y1 - cut], [x0, y0 + cut]];
    const top = outline.map(([a, b]) => [a, b, z]);
    const bottom = outline.map(([a, b]) => [a, b, z - thickness]);
    if (rise > 0) {
      for (let i = 0; i < 8; i++) {
        const j = (i + 1) % 8;
        polygon([top[i], top[j], bottom[j], bottom[i]], edge);
      }
    }
    polygon(top, face, edge);
  }
  function register(point, id, radius, description = "", priority = 1) {
    hits.push({xy: project(point), id, radius, description, priority});
  }
  function target(point, colour, size = 1.08) {
    const center = project(point), r = Math.max(4.3, scale * size);
    ellipse(center, r, r, null, "#fff", 3.3);
    ellipse(center, r, r, null, colour, 1.9);
  }
  function leader(point, text, colour = teal) {
    callouts.push({xy: project(point), text, colour});
  }

  function drawBoard(stage) {
    base(0, boardY, 0, 50.8, 38.1, 1.6, underside ? "#324b5d" : "#203648", "#0b1d2e", 1.4);
    for (const sign of [-1, 1]) {
      disk([sign * 20.32, boardY], 2.5, "#b6c6ca");
      disk([sign * 20.32, boardY], 1.6, "#071724");
      for (const other of [-1, 1]) disk([sign * 22.225, boardY + 15.875 * other], 1.1, "#071724", "#8ba0a6");
    }
    const numberSize = showLabels ? Math.min(12, scale * 1.37) : 0;
    for (let row = 1; row <= 17; row++) {
      const x = hole("A" + row)[0];
      if (numberSize >= 6.5) {
        for (const y of [boardY + 17, boardY - 17]) {
          label(row, project([x, y]), numberSize, row === 12 ? "#ffb776" : "#e4f0f7");
        }
      }
      for (const start of ["A", "F"]) {
        const half = strip(start + row);
        const occupied = selected && strip(selected) === half;
        const colour = occupied ? "#61e5d0" : underside ? "#c69459" : "#52616a";
        const a = hole(start + row), b = hole((start === "A" ? "E" : "J") + row);
        line([project(a), project(b)], colour, scale * (occupied || underside ? 1.9 : 0.56));
      }
      for (const col of cols) {
        const id = col + row, point = hole(id);
        const joint = jointByHole.get(id);
        const soldered = installed(id, stage);
        if (underside && soldered) {
          const radius = Math.max(3.2, scale * 1.02);
          const colour = ["", "#485467", "#91583b", "#643eb4", "#a9233a", "#d33553", "#175cb0", teal][joint.step];
          const center = project(point);
          ellipse(center, radius, radius, colour, "#fff", 0.9);
          if (showLabels && scale > 4.6) label(joint.number, center, Math.min(12, scale * 1.1), "white", "center", 700);
        } else {
          disk(point, 0.91, gold);
          disk(point, 0.6, soldered ? "#dfe5ed" : "#081621");
        }
        register(point, id, pitch * scale * 0.6, "", soldered ? 1 : 0);
      }
    }
    if (numberSize >= 6.5 && scale * tilt > 4.2) {
      for (const col of cols) {
        for (const x of [-23.1, 23.1]) label(col, project([x, hole(col + 1)[1]]), numberSize, "#e4f0f7");
      }
    }
    if (underside) return;
    if (page === 7) {
      for (const wire of wires) target(hole(wire.hole), wire.colour_hex);
      for (const id of [pads["LINK.a"], pads["LINK.b"]]) target(hole(id), teal);
    }
  }

  function drawModule(key, x, y, w, h, z, face, edge) {
    const llc = key === "LLC";
    const rows = Object.entries(pads).filter(([name]) => name.startsWith(key + "."));
    for (const [, id] of rows) {
      const [px, py] = hole(id);
      base(px, py, z - 1, 2.4, 2.4, z - 1, "#475062", "#101824");
    }
    base(x, y, z, w, h, 1.1, face, edge, 0.62);
    const chipY = y + (llc ? 0 : 1.25);
    const caption = llc ? "Level converter · LV row D3–D8 · HV row F3–F8" :
      "5 V buck · GND E10 · 5 V E11 · Vin E12 · En E13 left free";
    register([x, chipY, z], "", Math.min(w, h) * 0.49 * scale, caption);
    for (const i of llc ? [-5.1, -2.55, 2.55, 5.1] : [0]) {
      const chipWidth = llc ? 1.65 : 4.8;
      for (const dy of [-1, 1]) {
        base(x + i, chipY + dy * (llc ? 1.33 : 3), z + 0.25, chipWidth - 0.2, 0.55, 0.2, "#cdd4df", "#828b97");
      }
      base(x + i, chipY, z + 1.13, chipWidth, llc ? 2 : 5.6, 1.05, "#303744", "#121525");
    }
    if (!llc) {
      for (const side of [-1, 1]) {
        for (const offset of [0, 2.4, 4.8]) {
          base(x + side * 3.7, y - 1.4 + offset, z + 0.7, 1, 1.8, 0.7, "#dac092", "#7c583a");
        }
      }
      disk([x - 1.55, chipY + 1.83, z + 1.14], 0.26, "#89959c");
    }
    for (const [name, id] of rows) {
      const mark = name.split(".")[1].split("_")[0];
      const point = hole(id, z);
      disk(point, 0.99, gold, "#a07437");
      disk(point, 0.63, "#d7e0e8");
      const [px, py] = point;
      base(px, py, z + 0.67, 0.68, 0.68, 0.67, "#f6fcff", "#808b96");
      register(point, id, 1.22 * scale, "", 2);
      if (showLabels && scale >= 6.5 && tilt > 0.65) {
        const step = llc && id[0] === "F" ? -1 : 1;
        label(mark, project([px, py + step * 2.1, z]), Math.min(11, scale * 1.01), "#fff");
      }
    }
    if (showLabels && width < 455 && scale < 6.5) {
      label(llc ? "LV/HV" : "5 V", project([x, chipY, z + 1.3]), Math.min(10, scale * 2), "#fff");
    }
    leader([x, y, z + 1.2], llc ? "Level shift" : "5 V buck", face);
  }

  function conductor(path, colour, diameter, id) {
    const route = path.map(project);
    const lineWidth = scale * diameter;
    if (id) traces.push({route, id, radius: Math.max(3, lineWidth * 0.7)});
    line(route, "#091522ae", lineWidth + 1.6);
    line(route, colour, lineWidth);
    if (lineWidth > 3) line(route.map(([x, y]) => [x, y - lineWidth * 0.2]), "#ffffff64", lineWidth * 0.18);
  }
  function drawParts() {
    const linkA = pads["LINK.a"], linkB = pads["LINK.b"];
    conductor([hole(linkA), hole(linkA, 0.7), hole(linkB, 0.7), hole(linkB)], "#9aaabd", 1.05, linkA);
    leader(hole("B8", 0.7), "GND link", teal);
    const a = pads["R1.a"], b = pads["R1.b"];
    const x = (hole(a)[0] + hole(b)[0]) / 2, y = hole(a)[1];
    conductor([hole(a), hole(a, 1.3), hole(b, 1.3), hole(b)], "#c2cbd6", 0.43);
    const p = project([x, y, 1.3]);
    const grad = ctx.createLinearGradient(p[0], p[1] - scale, p[0], p[1] + scale);
    grad.addColorStop(0, "#c08f5e");
    grad.addColorStop(0.32, "#ffebbc");
    grad.addColorStop(1, "#b77f48");
    ctx.lineCap = "round";
    line([-1.85, 1.85].map(dx => project([x + dx, y, 1.3])), grad, 2.6 * scale);
    ctx.lineCap = "butt";
    ["#854d0e", "#171717", "#b91c1c", "#ad8430"].forEach((colour, i) => {
      const dx = [-1.84, -0.76, 0.32, 1.88][i];
      line([-1.2, 1.2].map(dy => project([x + dx, y + dy, 1.3])), colour, scale * 0.56);
    });
    ctx.lineCap = "round";
    register([x, y, 1.3], a, 3.3 * scale, "R1 · 1 kΩ · J9 to J15 · Brown, black, red, gold");
    leader([x, y, 1.3], "R1 · 1 kΩ", "#965831");

    drawModule("LLC", -8.89, boardY - 1.27, 15.24, 12.7, 4, "#bd2937", "#751824");
    drawModule("BUCK", 6.35, boardY + 2.2225, 10.16, 17.145, 4, "#5b379c", "#352057");

    const anode = pads["LED.A"], cathode = pads["LED.K"];
    const lx = (hole(anode)[0] + hole(cathode)[0]) / 2, ly = hole(anode)[1];
    for (const id of [anode, cathode]) conductor([hole(id), hole(id, 2.5)], "#cbdae2", 0.48);
    const rim = Array.from({length: 32}, (_, i) => {
      const theta = 2 * Math.PI * i / 32;
      return [lx + 2.92 * Math.min(0.83, Math.cos(theta)), ly + 2.92 * Math.sin(theta), 2.6];
    });
    polygon(rim, "#ef4349", "#910d1d");
    const dome = project([lx, ly, 8.3]);
    const [dx, dy] = dome;
    const lens = ctx.createRadialGradient(dx - scale, dy - scale, 0, dx, dy, scale * 2.6);
    lens.addColorStop(0, "#ffded3");
    lens.addColorStop(0.4, "#ff4f43");
    lens.addColorStop(1, "#af0b20");
    line([project([lx, ly, 3]), dome], "#c32032", scale * 4.9);
    ellipse(dome, scale * 2.5, scale * 2.5, lens, "#910d1d");
    register([lx, ly, 8.3], cathode, 2.7 * scale, "LED · Anode H15 · Flat rim toward H16 (cathode), facing row 17", 2);
    leader([lx, ly, 8.3], "LED · H16 −", "#b51e2b");
  }

  function drawTray() {
    base(0, 0, -9.4, 84, 82, 3.2, "#c5d2dc", "#788b9d", 3.6);
    base(0, 0, -9.35, 79.2, 77.2, 0.05, "#dbe4ea", "#9eb0bd", 2.2);
    function mount(x, y, z, r, colour) {
      line([project([x, y, -9.4]), project([x, y, z])], "#90a3b2", 2 * r * scale);
      disk([x, y, z], r, colour, "#657a8e");
      disk([x, y, z], 1.05, ink);
    }
    for (const x of [-1, 1]) {
      mount(x * 20.32, boardY, -1.6, 2.75, "#f0c160");
      for (const y of [-1, 1]) {
        mount(x * 37, y * 36.4, -6, 3.5, "#becdd9");
        mount(x * 29, -21.5 + y * 11.5, -4.8, 2.75, "#67c8ae");
      }
    }
    for (const y of [-0.2, 8.2]) base(30.7, y, -9.28, 3.6, 2.8, 0.07, "#647586", "#485663");
    if (page === 6) {
      leader([-29, -10, -4.8], "Pi mount");
      leader([20.32, boardY, -1.6], "Board mount", "#9d6227");
      leader([-37, 36.4, -6], "Lid boss", "#647586");
      leader([30.7, 4, -9.3], "Cable tie");
    }
  }

  function drawPi(stage) {
    base(0, -21.5, -3.2, 65, 30, 1.6, "#19795e", "#0b4236", 2.8);
    for (const x of [-29, 29]) {
      for (const y of [-33, -10]) {
        disk([x, y, -3.2], 2.7, gold);
        disk([x, y, -3.2], 1.38, ink);
      }
    }
    base(-25.2, -21.5, -1.7, 14, 12.4, 1.5, "#d5dee3", "#758897");
    for (let n = -1; n <= 1; n++) base(-27, -21.5 + n * 2.6, -1.55, 7, 1.15, 0.15, "#a9b5be", "#95a4af");
    base(-5, -22.8, -1.45, 12.4, 12.4, 1.75, "#293543", "#111c2e");
    for (const x of [-5, 16.3]) {
      register([x, -22, -1.45], "", scale * 7, "Pi Zero 2 W · Pin 1 at the microSD end · Header edge faces column A");
    }
    disk([-9.4, -27.2, -1.4], 0.52, "#94a0ac");
    if (showLabels && width < 455 && scale < 3.5) {
      label("Pi", project([-5, -22.8, -1.45]), Math.min(scale * 3, 10), "#e2f0ef");
    }
    base(16.3, -21.5, -1.8, 11.7, 11.7, 1.4, "#b6c5ce", "#6a8796");
    for (const x of [-20, 8.7, 21]) {
      base(x, -33.7, -0.6, x < 0 ? 11 : 7.4, 6.7, 2.6, "#d5dee3", "#758897");
      line([project([x - 2.6, -37.05, -1.6]), project([x + 2.6, -37.05, -1.6])], "#233244", scale);
    }
    if (showLabels && scale >= 3.5) label("ZERO 2 W", project([-5, -22.8, -1.45]), Math.min(scale * 1.7, 12), "#e2f0ef");
    base(0, -10, -0.7, 50.8, 5.08, 2.5, "#142128", "#0a181f");
    header.forEach(([x, y], i) => {
      const pin = i + 1;
      const wire = wires.find(w => w.pin === pin);
      const connected = wire && (stage.full || (stage.power && [4, 6].includes(pin)));
      const z = connected ? 9 : 4.7;
      if (connected) {
        base(x, y, z, 2.3, 2.3, 9.7, wire.colour_hex, "#142333");
      } else {
        base(x, y, z, 0.62, 0.62, 5.4, gold, "#bb914d");
      }
      const hint = wire ? wire.signal + " · " + (connected ? wire.colour + " to " + wire.hole : "Leave off in this view") : "No jumper";
      register([x, y, z], wire?.hole || "", 1.3 * scale, "Pi pin " + pin + " · " + hint);
    });
    const [x, y] = header[0];
    disk([x - 2.7, y - 1.35, -3.2], 0.97, "#fff");
    if (page === 4 && showLabels) label("1", project([x - 2.7, y - 1.35, -3.2]), Math.min(14, scale * 1.5), ink);
    leader([x - 2.7, y - 1.35, -3.2], "Pin 1");
    leader([16.3, -21.5, -1.8], "Pi Zero 2 W");
  }

  function drawWiring(stage) {
    if (stage.cable) {
      const end = stage.tray ? 43 : 34;
      conductor([[27.9, 4, -1], [end, 4, -1]], "#334654", 4.7);
      for (const core of cores) {
        const path = core.route.map(([x, y], i) => [x, y, i === 0 ? 0 : i === 4 ? -1 : 0.84]);
        conductor(path, core.colour_hex, 0.54, core.hole);
        disk(hole(core.hole, 0.3), 0.8, core.colour_hex, ink);
        register(hole(core.hole, 0.3), core.hole, scale * 1.2);
      }
      leader([end - 2, 4], "CN105", ink);
    }
    if (!stage.jumpers) return;
    for (const wire of wires) {
      const connected = stage.full || (stage.power && [4, 6].includes(wire.pin));
      const path = wire.route.slice(0, -1).map(([x, y], i) => [x, y, i ? 1.65 : 0.22]);
      if (connected) {
        const [x, y] = wire.route.at(-1);
        path.push([x, y + 1.15, 10.3], [x, y, 9]);
      } else if (!stage.pi) {
        const [x] = path.at(-1);
        path.push([x, -6.2, 1.65]);
        base(x, -7.7, 1.65, 2, 3.3, 1.1, "#30475c", ink);
        base(x, -8.6, 1.75, 2.2, 1.6, 0.1, "#f7eac0", "#b0a178");
      }
      conductor(path, wire.colour_hex, 0.92, wire.hole);
      disk(path[0], 0.8, wire.colour_hex, "#e2e8f0");
      register(path[0], wire.hole, scale * 1.22);
    }
  }

  function highlights(stage) {
    if (page === 9 || page === 12) {
      for (const item of page === 9 ? wires : cores) target(hole(item.hole, 0.3), item.colour_hex);
    }
    if (probeSeats[page]) {
      probeSeats[page].forEach((group, index) => {
        for (const id of group) {
          const high = page === 13 && ["D6", "F6", "E10"].includes(id);
          const point = hole(id, high ? 4 : 0);
          target(point, index === 0 ? teal : "#d12339");
          const role = index === 0 ? "DC return" : page === 13 ? "Check against A10 with power off" : "Red probe hole";
          register(point, id, scale * 1.18, role + " · " + describe(id), 3);
        }
      });
    }
    if (stage.power || page === 20) {
      for (const pin of page === 20 ? [2, 14, 17] : [2, 14]) {
        const point = [...header[pin - 1], 4.7];
        const role = {2: "5 V", 14: "GND", 17: "3.3 V"}[pin];
        target(point, pin === 14 ? teal : "#cd2735");
        register(point, "", 1.25 * scale, "Pi pin " + pin + " · " + role + " · Free test pin");
      }
    }
  }
  function drawPiKey(stage) {
    const spacing = Math.min(39, (width - 20) / 9);
    label("Pi pins 1–18 · Rings mark free test pins", [width / 2, height - 52], 11, ink);
    for (let pin = 1; pin <= 18; pin++) {
      const x = width / 2 + (Math.ceil(pin / 2) - 5) * spacing;
      const y = height - (pin % 2 ? 11 : 32);
      const wire = wires.find(w => w.pin === pin && (stage.full || [4, 6].includes(pin)));
      const probe = [2, 14].includes(pin) || (stage.full && pin === 17);
      const role = {2: "5 V", 14: "GND", 17: "3.3 V"}[pin];
      ellipse([x, y], 9.1, 9.1, wire ? wire.colour_hex : "#fff",
        probe ? (pin === 14 ? teal : "#cd2735") : "#c3d1dc", probe ? 2 : 0.8);
      label(pin, [x, y], 10, wire && pin !== 4 ? "#fff" : ink);
      const detail = probe ? role + " · Spare test pin" : "Leave free";
      hits.push({id: wire?.hole || "", xy: [x, y], radius: 12, priority: 4,
        description: wire ? describe(wire.hole) : "Pi pin " + pin + " · " + detail});
    }
  }
  function drawPinout() {
    const box = Math.min(85, (width - 20) / 5);
    label("Electrical order from the marked end", [width / 2, height - 49], 11, ink);
    for (const c of cores) {
      const x = width / 2 + (c.pin - 3) * box;
      const y = height - 29;
      ellipse([x, y], 6.7, 6.7, c.colour_hex, "#758699");
      label(c.pin, [x, y], 9, [3, 4].includes(c.pin) ? ink : "white");
      label(c.pin === 1 && page === 17 ? "+12 V · F1" : c.signal, [x, height - 11], 10, ink);
      hits.push({id: c.hole, priority: 4, xy: [x, y], radius: 19, description: "Pin " + c.pin + " · " + c.colour + " · " + c.signal +
        " · " + c.hole + (c.pin === 1 ? " · Fit verified F1 near this pin" : "")});
    }
  }
  function annotate() {
    if (!showLabels || width < 455 || zoom > 1.05 || Math.abs(yaw) > 0.68) return;
    for (const side of [-1, 1]) {
      const list = callouts.filter(item => Math.sign(item.xy[0] - width / 2) === side);
      list.sort((a, b) => a.xy[1] - b.xy[1]);
      let previous = side > 0 ? 51 : 18;
      for (const {xy, text, colour} of list) {
        const [x, y] = xy;
        const labelY = Math.max(previous + 26, Math.min(height - 30, y));
        const edge = side < 0 ? 105 : width - 105;
        if (side * (edge - x) < 32 || labelY > height - 16 || (page === 4 && project([-32.5, -21.5, -3.2])[0] < 105)) continue;
        previous = labelY;
        const bend = edge - side * 18;
        line([xy, [bend, labelY], [edge, labelY]], "#61758bbd", 1);
        ellipse(xy, 3, 3, colour, "white");
        const end = edge + side * 5;
        const left = side < 0 ? 7 : end;
        ctx.beginPath();
        ctx.roundRect(left, labelY - 11, 93, 22, 6);
        ctx.fillStyle = "#ffffffef";
        ctx.fill();
        ctx.strokeStyle = "#c8d7e2";
        ctx.stroke();
        label(text, [left + 46.5, labelY + 0.5], 11.5, ink);
        const detail = {
          "GND link": "B6 to B10 · Insulated link between the two ground strips",
          "Level shift": "LV row D3–D8 · HV row F3–F8 · Both GND pads must conduct",
          "5 V buck": "E10 ground · E11 output · E12 input · E13 En left free",
          "R1 · 1 kΩ": "J9 to J15 · Brown, black, red, gold",
          "LED · H16 −": "Anode H15 · Flat of rim at H16 facing row 17",
          "CN105": "Five cores · Fit F1 in the red core near pin 1 before installation",
          "Pin 1": "Physical pin 1 at the microSD end of the header",
          "Pi Zero 2 W": "Header along the edge facing column A",
          "Pi mount": "Four posts for the Pi · M2.5 × 6 mm",
          "Board mount": "Two centre posts for the mini board · M2.5 × 6 mm",
          "Lid boss": "Four posts for the lid · M2.5 × 8 mm",
          "Cable tie": "Run through both slots and secure the jacket",
        };
        hits.push({id: "", xy: [left + 46.5, labelY], priority: 5, radius: 48,
          tag: true, description: text + " · " + detail[text]});
      }
    }
  }

  function paint() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    if (width < 1 || height < 1) return;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * dpr)) canvas.width = Math.round(width * dpr);
    if (canvas.height !== Math.round(height * dpr)) canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.lineJoin = ctx.lineCap = "round";
    ctx.fillStyle = "#f0f5f8";
    ctx.fillRect(0, 0, width, height);
    ctx.fillStyle = "#cedce4";
    for (let x = 8; x < width; x += 19) {
      for (let y = 8; y < height; y += 19) ctx.fillRect(x, y, 1.25, 1.25);
    }
    const s = scene();
    fit(s);
    hits = [];
    traces = [];
    callouts = [];
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 26, width, height - (s.pinout || s.piKey ? 89 : 26));
    ctx.clip();
    if (s.tray) drawTray();
    if (s.pi) drawPi(s);
    if (underside || (page !== 4 && page !== 6)) {
      drawBoard(s);
      if (!underside) {
        if (s.modules) drawParts();
        drawWiring(s);
        highlights(s);
      }
    }
    if (selected) {
      const item = hits.findLast(h => h.id === selected && !h.description);
      if (item) {
        const r = Math.max(7, scale * 1.24);
        ellipse(item.xy, r, r, null, "white", 3.5);
        ellipse(item.xy, r, r, null, "#01af96", 2);
      }
    }
    annotate();
    ctx.restore();
    const title = underside ? "SOLDER SIDE · MIRRORED" : page === 4 ? "PI HEADER" :
      page === 6 ? "CASE FLOOR" : s.tray ? "OPEN CASE · CUTAWAY" : "COMPONENT SIDE";
    label(title, [11, 15], 10.5, teal, "left", 750);
    label(zoom.toFixed(1) + "×", [width - 11, 15], 11, ink, "right");
    if (s.pinout) drawPinout();
    if (s.piKey) drawPiKey(s);
  }

  function inspect(x, y) {
    let best = null, distance = Infinity, priority = -1;
    for (const wire of traces) {
      for (let i = 1; i < wire.route.length; i++) {
        const [a, b] = wire.route[i - 1], [u, v] = wire.route[i];
        const dx = u - a, dy = v - b;
        const t = Math.min(1, Math.max(0, ((x - a) * dx + (y - b) * dy) / (dx * dx + dy * dy || 1)));
        const d = Math.hypot(x - a - t * dx, y - b - t * dy);
        if (d <= wire.radius && d <= distance) {
          distance = d;
          priority = 1;
          best = wire;
        }
      }
    }
    for (const hit of hits) {
      const d = Math.hypot(x - hit.xy[0], y - hit.xy[1]);
      if (hit.tag && Math.abs(y - hit.xy[1]) > 11) continue;
      if (d <= hit.radius && (hit.priority > priority || (hit.priority === priority && d <= distance))) {
        priority = hit.priority;
        distance = d;
        best = hit;
      }
    }
    selected = best?.id || "";
    if (best?.description) info.textContent = best.description;
    else message();
    paint();
  }
  function position(view) {
    underside = view === "bottom";
    yaw = pitchAngle = panX = panY = 0;
    if (view === "reset" && [1, 2, 3, 6, 14, 22].includes(page)) {
      yaw = -0.26;
      pitchAngle = 0.72;
    }
    selected = "";
    zoom = 1;
    message();
    paint();
  }
  function magnify(factor, x = width / 2, y = height / 2) {
    const next = Math.max(0.75, Math.min(4, zoom * factor));
    const shift = (offset, dim, pointer) => next <= 1 ? 0 :
      offset * next / zoom + (pointer - dim / 2) * (1 - next / zoom);
    panX = shift(panX, width, x);
    panY = shift(panY, height, y);
    zoom = next;
    paint();
  }
  function local(event) {
    const rect = canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }
  let moved = false;
  canvas.style.touchAction = "none";
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    canvas.setPointerCapture(event.pointerId);
    const point = local(event);
    if (!active.size) moved = false;
    active.set(event.pointerId, point);
  });
  canvas.addEventListener("pointermove", event => {
    if (!active.has(event.pointerId)) return;
    const [x, y] = local(event);
    const [a, b] = active.get(event.pointerId);
    const dx = x - a, dy = y - b;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    moved = true;
    active.set(event.pointerId, [x, y]);
    if (active.size > 1) {
      const [, [u, v]] = [...active].find(([id]) => id !== event.pointerId);
      magnify(Math.hypot(u - x, v - y) / Math.max(1, Math.hypot(u - a, v - b)), (x + u) / 2, (y + v) / 2);
    } else {
      if (zoom > 1 && !event.shiftKey) {
        panX = Math.max(-width * zoom / 2, Math.min(width * zoom / 2, panX + dx));
        panY = Math.max(-height * zoom / 2, Math.min(height * zoom / 2, panY + dy));
      } else {
        yaw += dx * 0.012;
        pitchAngle = Math.max(0, Math.min(1.15, pitchAngle + dy * 0.012));
      }
      paint();
    }
  });
  canvas.addEventListener("pointerup", event => {
    if (active.delete(event.pointerId) && !moved) inspect(...local(event));
  });
  canvas.addEventListener("lostpointercapture", event => active.delete(event.pointerId));
  new ResizeObserver(paint).observe(canvas);
  position("reset");
  return {
    show(number) { page = Number(number); position("reset"); },
    top() { position("top"); },
    bottom() { position("bottom"); },
    reset() { position("reset"); },
    zoom(factor) { magnify(factor); },
    labels(enabled) { showLabels = enabled; paint(); },
  };
}
