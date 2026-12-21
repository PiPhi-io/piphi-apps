import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import manifest from "../package.source.json" with { type: "json" };
import { formatEventTime, groupEvents, lifecycleMessage, normalizeEvents, normalizeStatus } from "../src/view-model.js";

test("the only requested binding is the read-only agenda feed", () => {
  const [widget] = manifest.widgets;
  assert.deepEqual(widget.permissions, []);
  assert.equal(widget.binding_slots.length, 1);
  const [slot] = widget.binding_slots;
  assert.equal(slot.id, "agenda");
  assert.deepEqual(slot.binding_modes, ["read"]);
  assert.deepEqual(slot.value_kinds, ["json"]);
  assert.deepEqual(slot.capability_requirements, ["calendar_events"]);
});

test("date-only events stay on their calendar day and use exclusive end dates", () => {
  const timezone = "America/Los_Angeles";
  const events = normalizeEvents([
    { title: "Today", start: "2026-09-07" },
    { title: "Yesterday", start: "2026-09-06", end: "2026-09-07" },
    { title: "Evening", start: "2026-09-08T04:00:00Z" },
  ], { now: new Date("2026-09-08T02:00:00Z"), timezone });
  assert.deepEqual(events.map(e => e.title), ["Today", "Evening"]);
  const groups = groupEvents(events, "en-US", timezone);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].label, "Monday, Sep 7");
});
test("normalizes sanitizes bounds and orders events",()=>{const now=new Date("2026-09-07T12:00:00Z");const events=normalizeEvents([{id:"b",title:"Later\u0000",start:"2026-09-08T13:00:00Z",end:"2026-09-08T14:00:00Z"},{id:"a",title:"All day",start:"2026-09-08",end:"2026-09-09"},{title:"bad",start:"nope"}],{now,days:3});assert.equal(events.length,2);assert.equal(events[0].allDay,true);assert.equal(events[1].title,"Later");assert.equal(groupEvents(events,"en-US","UTC").length,1);assert.equal(formatEventTime(events[0],"en-US","UTC","All day"),"All day");});
test("covers lifecycle and empty states",()=>{for(const status of["loading","live","stale","offline","reconnecting","denied","error"])assert.equal(normalizeStatus(status),status);assert.equal(normalizeStatus("mystery"),"error");assert.equal(lifecycleMessage("live",0,{empty:"Empty",waiting:"Wait"}),"Empty");assert.equal(lifecycleMessage("loading",0,{empty:"Empty",waiting:"Wait"}),"Wait");});
test("declares accessibility responsive theme RTL and reduced motion behavior",()=>{const source=readFileSync(new URL("../src/widget.js",import.meta.url),"utf8");for(const token of["tabindex=\"0\"","aria-live","focus-visible","@media(max-width:420px)","color-scheme:light dark","prefers-reduced-motion","localization?.direction"])assert.ok(source.includes(token),token);});
