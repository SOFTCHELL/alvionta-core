"use strict";
const $ = (id) => document.getElementById(id);
const initialEvents = [
  ["Run created", "Budget: 5 reservation units"],
  ["Local task completed", "Prepare brief"],
];
const stages = [
  {phase:"Awaiting approval", phaseClass:"idle", units:0, model:"Approval required", modelClass:"warn", downstream:"Waiting", downClass:"idle", explanation:"Review the synthetic input. No model dispatch is allowed until it is approved.", action:"Approve and dispatch", events:[]},
  {phase:"Running", phaseClass:"active", units:5, model:"Running", modelClass:"active", downstream:"Waiting", downClass:"idle", explanation:"The request reserves 5 units and records external dispatch. Simulate losing the worker before the outcome is recorded.", action:"Simulate worker failure", events:[["Approval granted","Model review"],["External dispatch started","Reservation: 5 units"]]},
  {phase:"Needs review", phaseClass:"warn", units:5, model:"Needs review", modelClass:"warn", downstream:"Blocked", downClass:"warn", explanation:"The lease has expired. New dispatch is blocked and no second model call is attempted. Simulate independently verifying that the request completed.", action:"Reconcile verified outcome", events:[["Approval granted","Model review"],["External dispatch started","Reservation: 5 units"],["Lease expired","Outcome uncertain; no automatic replay"]]},
  {phase:"Complete", phaseClass:"ok", units:5, model:"Done", modelClass:"ok", downstream:"Done", downClass:"ok", explanation:"The simulated verified outcome is recorded and downstream work resumes. The reservation remains allocated; real provider charges are not measured.", action:"Run again", events:[["Approval granted","Model review"],["External dispatch started","Reservation: 5 units"],["Lease expired","Outcome uncertain; no automatic replay"],["Review resolved","Verified mock outcome"],["Local task completed","Package result"]]},
];
let current = 0;
function badge(id, text, cls) { const el=$(id); el.textContent=text; el.className="pill "+cls; }
function render() {
  const s=stages[current];
  badge("phase",s.phase,s.phaseClass);
  badge("model",s.model,s.modelClass);
  badge("downstream",s.downstream,s.downClass);
  $("budget").textContent=s.units+" / 5 units";
  $("meter").setAttribute("aria-valuenow",String(s.units));
  $("fill").style.width=(s.units/5*100)+"%";
  $("explanation").textContent=s.explanation;
  $("next").textContent=s.action;
  const list=$("events"); list.replaceChildren();
  [...initialEvents,...s.events].forEach(([event,detail],i)=>{
    const li=document.createElement("li"), index=document.createElement("span"), box=document.createElement("div"), title=document.createElement("strong"), sub=document.createElement("small");
    index.className="event-index"; index.textContent=String(i+1).padStart(2,"0"); title.textContent=event; sub.textContent=detail; box.append(title,sub); li.append(index,box); list.append(li);
  });
}
$("next").addEventListener("click",()=>{current=(current+1)%stages.length;render();});
$("reset").addEventListener("click",()=>{current=0;render();});
render();
