// This record belongs to one physical controller. Reading ahead never marks a step complete.
function buildTasks(model) {
  const tasks = {};
  for (const page of model.pages) {
    tasks[page.number] = {checks: [], fields: []};
  }
  const add = (n, ...rows) => tasks[n].checks.push(...rows.map(text => [text]));
  const fields = (n, ...rows) => tasks[n].fields.push(...rows);
  fields(4,"Pi hostname","USB peak (mA)");
  fields(5,["50 mm scale bar (mm)",49.7,50.3],["Worst hole error (mm)",0,0.3]);
  add(6,"Pi and interface board sit flat. All ten tapped holes are clear of plastic.");
  add(7,"No loose strand or cut in the insulation. The female housings fit without tension.");
  tasks[8].checks = model.solder.slice(0,5).map(s => [s.title,s.text]);
  add(8,"Magnifier check on both sides. Separate E11, E12 and E13 joints. No solder bridges.");
  for (const w of model.board.wires) {
    add(9,w.hole+" · "+w.colour+" · "+w.cut_length+" mm · for Pi pin "+w.pin+" ("+w.signal+")");
  }
  fields(10,"Measured run (mm)","Cable cut (mm)","Space for the F1 holder and joints, L × W × D (mm)");
  add(11,"Practice contact passed the pull test. Each seated contact stays put under a gentle tug.");
  for (const c of [...model.board.cores].sort((a,b) => a.pin-b.pin)) {
    add(12,"Cavity "+c.pin+" · "+c.colour+" · "+c.signal+" · "+c.hole+" · "+c.free_length+" mm free");
  }
  tasks[13].checks = model.checks.map(k => [k.key+" · "+k.check,"Expect "+k.expect+". Check for "+k.catches+"."]);
  add(14,"Continuity from A10 to plug pin 2, C10, E10, D6 and F6.",
    "No sustained beep to A10 from C12, J5, A11 or A5. Probe C12 directly even with the holder empty.",
    "Repeated K1, K2, K3, K4, K6, K7 and K11 after mounting and clamping the jacket.");
  add(15,"Supply output is isolated. No unintended connection to chassis or earth through the leads or recorder.",
    "Supply off while wiring. Pin 1 positive, pin 2 return. Pins 3–5 insulated individually. No Pi or USB.");
  fields(15,["Supply (V)",11.8,12.2],"Unloaded limit (mA)","Settled current (mA)",["Buck output (V)",4.9,5.25]);
  for (const n of [16,18]) {
    add(n,"Power off. Only Pi pins 6 and 4 wired. A10 to pin 14 and A11 to pin 2 both conduct.",
      "Saved cold-start and Wi-Fi traces. No current clipping, voltage dips, heating or resets.");
    fields(n,"Loaded limit (mA)","Input rise time (ms)","Cold start peak (mA)","Cold pulse (ms)",
      "Idle (mA)","Wi-Fi peak (mA)","Wi-Fi pulse (ms)",["Pi minimum after startup (V)",4.8,5.25],"Trace reference");
  }
  add(17,"Source capacity, fault range and upstream protection verified for this unit.",
    "DC ratings, temperature, repeated startup pulses and worst-case clearing verified against cable and board limits.",
    "Empty holder secured in red near pin 1. Joints insulated separately and supported.");
  fields(17,"Source limits and reference","Fault current range (A)","Fuse part and rating","Holder part","Clearing calculation reference","Verified by / date");
  tasks[18].checks.unshift(["Empty holder. Pin 1 to C12 open. No short from C12 to A10."],
    ["Correct fuse fitted. Pin 1 to C12 conducts. Pin 2 to C10 conducts in both states. K1 and K2 passed."]);
  tasks[18].fields.unshift(["Fused buck, unloaded (V)",4.9,5.25]);
  add(18,"K1 and K2 repeated after testing. Supply, instruments and test header removed. All seven ends taped.");
  fields(19,["CN105 input (V)",9,13],["Buck output (V)",4.9,5.25],["Unit 5 V (V)",4.5,5.5],["Unpowered LV (V)",0,0.5,true]);
  add(20,"A11 to Pi pin 2 conducts.","A5 to Pi pin 17 conducts.","A10 to Pi pin 14 conducts.");
  fields(21,["Loaded input (V)",9,13],["Loaded Pi supply (V)",4.8,5.25],"Serial speed and status","First day observations");
  return tasks;
}

function acceptable(field, raw) {
  if (!Array.isArray(field)) return true;
  if (typeof raw !== "string" || raw.trim() === "") return false;
  const value = Number(raw);
  return Number.isFinite(value) && value >= field[1] && (field[3] ? value < field[2] : value <= field[2]);
}

function signoffBlock(tasks, n, book) {
  const task = tasks[n];
  const row = book[n] || {};
  if (n >= 14 && n <= 21 && !book[n-1]?.done) return "Complete the checks for Step "+(n-3)+" first.";
  if (task.checks.some((_,i) => !row["c"+i])) return "Verify every check above before signing off.";
  if (task.fields.some((f,i) => !acceptable(f,row["f"+i]))) return "Enter every reading that has a stated range, within that range. Stop and investigate a reading outside it.";
  if (n >= 15 && n <= 18 && task.fields.some((_,i) => !row["f"+i]?.trim())) return "Record the measurements and evidence before signing off.";
  return "";
}

// Read a stored log. Clear, in page order, each sign-off whose own rules no longer hold.
function readLog(tasks, text) {
  const log = text ? JSON.parse(text) : null;
  if (!Array.isArray(log?.units) || !log.units.length || !log.units.every(u => u?.book)) return null;
  for (const {book} of log.units) {
    for (const n of Object.keys(tasks).map(Number)) {
      if (book[n]?.done && signoffBlock(tasks,n,book)) book[n].done=false;
    }
  }
  return log;
}

function startGuide() {
  "use strict";
  const $ = id => document.getElementById(id);
  const model = JSON.parse($("manual").textContent);
  const tasks = buildTasks(model);
  const pages = model.pages;
  const byNumber = n => pages[n-1];
  const viewer = createBoardViewer($("board"), $("info"), model.board);
  const phases = [[1,"Start"],[3,"Prepare"],[7,"Solder"],[13,"Test"],[19,"Install"]];
  const cautions = {
    1:"Build and test one controller first. Keep it off CN105 until the ground checks, fuse verification and fused bench tests pass.",
    2:"F1 only covers downstream overcurrent on the red lead. It cannot protect the lead before the holder, the separate 5 V supply or the data lines.",
    3:"The LED flat marks the cathode. Check with the meter. Lead length can mislead.",
    4:"USB for the bare Pi only. Leave every header pin free. Unplug USB after shutdown.",
    5:"Use the PDF at 100% on paper. Verify the printed scale bar before comparing any holes. Screen dimensions vary.",
    6:"Print the PDF template at 100%. Check fit on paper before tapping the case.",
    7:"Disconnect all power. Use eye protection and fume extraction for soldering.",
    8:"View from below mirrors left and right. Row 1 moves to the right. Inspect both sides before the next part.",
    9:"Keep each female end taped separately. The Pi stays disconnected.",
    10:"Mains hazard. Turn off the breaker feeding the unit and wait five minutes before opening it. Follow the full procedure below.",
    11:"Confirm the painted end before inserting any contact. The mating face reverses the wire-side view.",
    12:"No loose strand at red C12. A connection to row 11 can destroy the Pi. Row 13 can damage the buck.",
    13:"No power. Disconnect the supply, Pi and indoor unit. Check that the rails have discharged before using continuity, resistance or diode mode.",
    14:"Pin 2 is the shared DC return. Keep that connection intact. Check each supply rail separately for a short to it.",
    15:"Check the supply and recorder for earth paths. Never disconnect instrument protective earth. USB and the indoor unit stay disconnected.",
    16:"A scope ground clip can connect the circuit to earth. Use suitable isolated inputs. Record the true peaks, including startup.",
    17:"STOP if source limits or clearing data are missing. The F1 rating is unverified. Never short CN105 to measure fault current.",
    18:"An empty holder must interrupt the red lead. Confirm the black return still conducts. Never bypass F1.",
    19:"STOP unless F1 is verified and the fused tests passed. Remove all bench gear. Breaker off and five minutes before plugging in. Use a helper as shown.",
    20:"Breaker off. Confirm all three pins while unpowered before commissioning.",
    21:"Use a helper. Place probes only while power is off. Keep USB and bench instruments disconnected from the installed controller.",
    22:"Shut the Pi down, switch off the breaker and wait five minutes before opening or unplugging. Follow the specific checks below."
  };
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function button(text, click) {
    const el = node("button", text);
    el.onclick = click;
    return el;
  }
  const key = "ac-control.build.v1";
  const fresh = () => ({name:"",book:{}});
  let data = {active:0,units:[fresh()]};
  let persistent = true;
  // The stored text this tab last read or wrote.
  let stored = null;
  try {
    stored = localStorage.getItem(key);
    const saved = readLog(tasks,stored);
    if (saved?.units[saved.active]) data = saved;
  } catch { persistent = false; }
  const unit = () => data.units[data.active];
  const book = () => unit().book;
  const unitName = (u,i) => u.name.trim() || "Controller "+(i+1);
  function save() {
    const text = JSON.stringify(data);
    try { localStorage.setItem(key, text); stored = text; } catch { persistent = false; }
    storageNote();
  }
  function storageNote() {
    $("storage").textContent = !persistent
      ? "Local storage unavailable. Export the check log before closing this tab."
      : location.protocol === "file:"
        ? "Saved in this browser only. Export the check log before moving or replacing this file."
        : "Saved in this browser only. Export the check log when you stop: Safari deletes it after seven days without a visit.";
  }
  // Take over what another tab wrote. This tab keeps its own controller. Writing here would make two tabs
  // answer each other without end.
  function sync() {
    try {
      const text = localStorage.getItem(key);
      if (!text || text === stored) return;
      const saved = readLog(tasks,text);
      if (!saved?.units[data.active]) return;
      stored = text;
      data.units = saved.units;
    } catch { return; }
    record();
    if ($("drawer").open && $("drawer-title").textContent === "Check log") openLog();
  }
  let page = 1;
  function updateCaution(n) {
    const blocked = n >= 19 && n <= 21 && !book()[18]?.done;
    $("alert").textContent = (blocked ? "Preview only. Steps 11–16 still need sign-off. " : "") + cautions[n];
    $("alert").className = [10,13,15,16,17,18,19,20,21,22].includes(n) ? "stop" : "";
  }
  function progress() {
    $("score").textContent = pages.filter(p => p.gate && book()[p.number]?.done).length+"/19";
    for (const [i,bar] of [...$("rail").children].entries()) {
      bar.classList.toggle("done", Boolean(book()[i+1]?.done));
    }
  }
  function record() {
    const n = page, task=tasks[n], area=$("entries"), row=book()[n] ||= {};
    area.replaceChildren();
    $("log-title").textContent = unitName(unit(),data.active)+" / Page "+n;
    $("record-heading").textContent = n===1 ? "Before you begin" : n===2 ? "Trace the circuit" : n===22 ? "Troubleshooting record" : "Check before continuing";
    const gate=node("input"), reason=node("p",undefined,"hint");
    gate.type="checkbox";
    gate.checked=Boolean(row.done);
    function refresh(edited=true) {
      const block = signoffBlock(tasks,n,book());
      gate.disabled = Boolean(block);
      reason.textContent=block;
      if (block) gate.checked=false;
      row.done=gate.checked;
      if (!row.done && n>=13 && n<=21) {
        for(let i=n+1;i<=21;i++) if(book()[i]) book()[i].done=false;
      }
      progress();
      updateCaution(n);
      if (edited) save(); else storageNote();
    }
    if (n===1) {
      for (const rule of model.safety) area.append(node("p",rule,"item"));
      area.append(button("Name this controller",openLog));
    }
    if (n===2) area.append(node("p","Follow the red lead through F1 to buck Vin. Black joins CN105 pin 2 to the buck and level converter grounds and Pi pin 6. Yellow supplies only the high side of the level converter."));
    if (n===22) area.append(button("View or export check log",openLog));
    if (n===4) {
      for(const cmd of model.commands.slice(0,4)) {
        const div=node("div",undefined,"item");
        div.append(node("b",cmd.where),node("code",cmd.text),node("small",cmd.expect));
        area.append(div);
      }
    }
    for(const [i,[text,more]] of task.checks.entries()){
      const label=node("label",undefined,"check"), input=node("input"), copy=node("span",text);
      input.type="checkbox";
      input.checked=Boolean(row["c"+i]);
      if(more) copy.append(node("small",more));
      input.onchange=()=>{row["c"+i]=input.checked; refresh();};
      label.append(input,copy);
      area.append(label);
    }
    if(task.fields.length) {
      const group=node("div",undefined,"fields");
      task.fields.forEach((f,i)=>{
        const limited=Array.isArray(f);
        const label=node("label",limited ? f[0]+" · "+(f[3]?"under "+f[2]:f[1]+" to "+f[2]):f);
        const input=node("input");
        if(limited) {
          input.type="number"; input.step="any"; input.min=f[1]; input.max=f[2];
        }
        input.value=row["f"+i]||"";
        input.oninput=()=>{
          if (n >= 13 && n <= 21) gate.checked = false;
          row["f"+i]=input.value;
          input.setCustomValidity(input.value && !acceptable(f,input.value)?"Stop and check this reading.":"");
          refresh();
        };
        label.append(input);
        group.append(label);
      });
      area.append(group);
    }
    const label=node("label","Observations and rework","notes"), note=node("textarea");
    note.value=row.note || "";
    note.oninput=()=>{row.note=note.value;save();};
    label.append(note);area.append(label);
    if(byNumber(n).gate) {
      const main=node("label",undefined,"check gate");
      main.append(gate,node("strong",byNumber(n).gate));
      gate.onchange=()=>refresh();
      area.append(main,reason);
    }
    refresh(false);
  }
  function report() {
    const out=[unitName(unit(),data.active),"ac-control / CN105",new Date().toISOString()];
    for(const p of pages){
      const r=book()[p.number]||{}, t=tasks[p.number];
      out.push("",p.title);
      t.checks.forEach(([text],i)=>out.push((r["c"+i]?"[x] ":"[ ] ")+text));
      t.fields.forEach((f,i)=>out.push((Array.isArray(f)?f[0]:f)+" = "+(r["f"+i]||"____")));
      if(p.gate) out.push((r.done?"[x] ":"[ ] ")+p.gate);
      if(r.note) out.push(r.note);
    }
    const a=node("a");
    a.download="ac-control-log-"+(data.active+1)+".txt";
    a.href=URL.createObjectURL(new Blob([out.join("\n")],{type:"text/plain"}));
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
  }
  function drawer(title) {
    $("drawer-title").textContent=title;
    const area=$("drawer-content");
    area.replaceChildren();
    if(!$("drawer").open) $("drawer").showModal();
    $("drawer").scrollTop=0;
    return area;
  }
  function openLog() {
    const area=drawer("Check log"), sw=node("div",undefined,"switch"), select=node("select");
    select.setAttribute("aria-label","Select controller");
    data.units.forEach((u,i)=>select.add(new Option(unitName(u,i),i)));
    select.value=data.active;
    const choose=i=>{ data.active=i;save();record();openLog(); };
    select.onchange=()=>choose(Number(select.value));
    sw.append(select,button("+ New controller",()=>choose(data.units.push(fresh())-1)),button("Export .txt",report));
    const name=node("input"),label=node("label","Controller name");
    name.placeholder=unitName(unit(),data.active);name.value=unit().name;name.maxLength=60;
    name.oninput=()=>{
      unit().name=name.value;
      select.selectedOptions[0].text=unitName(unit(),data.active);
      $("log-title").textContent=unitName(unit(),data.active)+" / Page "+page;
      save();
    };
    label.append(name);area.append(sw,node("p",$("storage").textContent,"hint"),label);
    area.append(node("p","Use a separate log for each unit. Removing a sign-off from the meter checks onward clears the later sign-offs. Measurements are kept.","hint"));
    for(const p of pages){
      const row=book()[p.number]||{};
      if(!p.gate && !row.note && p.number!==22) continue;
      const item=node("div",undefined,"item");
      const link=button((row.done?"✓  ":p.gate?"○  ":"")+p.title,()=>{$("drawer").close();go(p.number);});
      if(row.done)link.className="passed";
      item.append(link);
      if(row.note)item.append(node("small",row.note));
      area.append(item);
    }
  }
  function parts() {
    const area=drawer("Parts & tools"), search=node("input"), list=node("div");
    search.type="search"; search.placeholder="Find a part, tool or part number";
    search.setAttribute("aria-label","Search parts");
    function filter() {
      list.replaceChildren();
      for(const row of model.parts) {
        if(!row.join(" ").toLowerCase().includes(search.value.toLowerCase()))continue;
        const [name,part,quantity,unit,status,purpose]=row;
        const item=node("div",undefined,"item");
        item.append(node("b",name),node("span",[part,quantity+" "+unit,status].filter(Boolean).join(" · ")),node("small",purpose));
        list.append(item);
      }
      if(!list.children.length) list.append(node("p","No matches. Try a shorter name."));
    }
    search.oninput=filter;area.append(search,list);filter();search.focus();
  }
  let enlarged=false;
  const phone=()=>window.innerWidth<620;
  function drawSheet(panel=-1) {
    $("panels").value=panel;
    const svg=$("page-"+page).content.firstElementChild.cloneNode(true);
    const box=byNumber(page).panels[panel]?.[1];
    const [x,y,w,h]=box||[0,0,612,792];
    if(box) svg.setAttribute("viewBox",[x-1,y-1,w+2,h+2].join(" "));
    const whole="min(100%, "+Math.round(w*2.1)+"px)";
    // On a phone a full-width panel stays readable and scrolls sideways.
    svg.style.width=enlarged ? Math.round(w*2.5)+"px" : box&&phone() ? "max("+whole+", "+Math.round(w*1.45)+"px)" : whole;
    $("art").replaceChildren(svg);
    $("art").scrollTop=0; $("art").scrollLeft=0;
    $("prior").disabled=panel<0;
    $("after").disabled=panel>=byNumber(page).panels.length-1;
    $("fit").setAttribute("aria-pressed",!box&&!enlarged);
    $("detail").setAttribute("aria-pressed",enlarged);
  }
  function read(panel) {
    enlarged=false;
    drawSheet(panel);
    $("instructions").scrollIntoView();
  }
  function go(n) {
    if(!byNumber(n))return;
    page=n;
    const p=byNumber(n), phase=phases.findLastIndex(([start])=>n>=start);
    const items=[...$("phases").children];
    items.forEach((el,i)=>i===phase ? el.setAttribute("aria-current","step") : el.removeAttribute("aria-current"));
    [...$("rail").children].forEach((el,i)=>i+1===n ? el.setAttribute("aria-current","page") : el.removeAttribute("aria-current"));
    $("counter").textContent="Page "+n+" / "+pages.length;
    $("steps").value=n;
    $("phase").textContent=p.gate ? phases[phase][1]+" / Step "+(n-2)+" of 19" : n===22?"Reference":"Overview / CN105";
    $("title").textContent=p.title.replace(/^Step \d+: /,"");
    $("subtitle").textContent=p.subtitle;
    $("prev").disabled=n===1;
    $("next").textContent=n===22?"Check log":n===21?"Fixes →":"Next →";
    $("to-record").textContent=p.gate?"Checks & readings":n===1?"Safety rules":n===2?"Circuit notes":"Log";
    $("contents").replaceChildren();
    $("panels").replaceChildren(new Option("Complete sheet",-1));
    p.panels.forEach(([title],i)=>{
      $("contents").append(button(title,()=>read(i)));
      $("panels").add(new Option(title,i));
    });
    viewer.show(n); enlarged=false;drawSheet();record();
    try {history.replaceState(null,"","#"+p.key);} catch { /* File URL may be read-only. */ }
    window.scrollTo(0,0);
  }
  for(const [i,[n,title]] of phases.entries()){
    const btn=button(title,()=>go(n));
    btn.prepend(node("span","0"+(i+1)));
    $("phases").append(btn);
  }
  pages.forEach(p=>{
    $("steps").add(new Option(p.title,p.number));
    const b=button("",()=>go(p.number));
    b.title=p.title;b.setAttribute("aria-label",p.title);$("rail").append(b);
  });
  for(const b of document.querySelectorAll("[data-view]")) b.onclick=()=>viewer[b.dataset.view]();
  for(const b of document.querySelectorAll("[data-zoom]")) b.onclick=()=>viewer.zoom(Number(b.dataset.zoom));
  $("labels").onclick=()=>{
    const on=$("labels").getAttribute("aria-pressed")!=="true";
    $("labels").setAttribute("aria-pressed",on);viewer.labels(on);
  };
  $("panels").onchange=()=>drawSheet(Number($("panels").value));
  $("prior").onclick=()=>drawSheet(Number($("panels").value)-1);
  $("after").onclick=()=>drawSheet(Number($("panels").value)+1);
  $("fit").onclick=()=>{enlarged=false;drawSheet();};
  $("detail").onclick=()=>{enlarged=!enlarged;drawSheet(Number($("panels").value));};
  $("steps").onchange=()=>go(Number($("steps").value));
  $("parts").onclick=parts;$("log").onclick=openLog;$("close").onclick=()=>$("drawer").close();
  $("prev").onclick=()=>go(page-1);$("next").onclick=()=>page===22?openLog():go(page+1);
  $("read").onclick=()=>read(phone()?0:-1);
  $("to-record").onclick=()=>$("record").scrollIntoView();
  const fromHash=()=>go(pages.find(p=>p.key===location.hash.slice(1))?.number||1);
  window.addEventListener("hashchange",fromHash);
  window.addEventListener("storage",sync);
  document.addEventListener("visibilitychange",()=>{ if(document.visibilityState==="visible") sync(); });
  fromHash();
}
if(typeof document !== "undefined") startGuide();
