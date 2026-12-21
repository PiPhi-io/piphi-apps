import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import source from "../package.source.json" with { type: "json" };
import catalog from "../widget-capability-catalog.json" with { type: "json" };
import { commandForAction, normalizeStatus, normalizeVacuumState, pathData, polygonPoints } from "../src/view-model.js";

test("only the vacuum binding has the catalog's exact command authority", () => {
  const [widget] = source.widgets;
  const implemented = catalog.rows.filter(row => row.status === "implemented");
  assert.deepEqual(widget.binding_slots.flatMap(slot => slot.capability_requirements), implemented.flatMap(row => row.consumes));
  assert.deepEqual(widget.permissions, ["host.executeCommand"]);
  assert.deepEqual(widget.allowed_commands, implemented.find(row => row.id === "safe-controls").interactions);
  assert.deepEqual(widget.binding_slots.filter(slot => slot.binding_modes.includes("read-write")).map(slot => slot.id), ["vacuum"]);
  assert.deepEqual(widget.binding_slots[0].required_commands, widget.allowed_commands);
  for (const action of widget.allowed_commands) assert.equal(commandForAction(action, ["k"]).commandName, action);
  for (const action of catalog.rows.find(row => row.status === "excluded").interactions)
    assert.throws(() => commandForAction(action), /Unsupported/);
});
test("bounds malformed and oversized map data",()=>{const model=normalizeVacuumState({battery_percent:250,vacuum_position:{x:-2,y:999},vacuum_map:{width:100,height:80},cleaning_path:Array.from({length:6000},(_,i)=>({x:i,y:i})),vacuum_rooms:[{id:"k",name:"Kitchen\u0000",polygon:[{x:0,y:0},{x:50,y:0},{x:50,y:40}]}]});assert.equal(model.battery,100);assert.deepEqual(model.position,{x:0,y:80});assert.equal(model.path.length,5000);assert.equal(model.rooms[0].name,"Kitchen");assert.match(pathData(model.path),/^M /);assert.equal(polygonPoints(model.rooms[0].polygon),"0,0 50,0 50,40");});
test("commands fail closed and rooms are deduplicated",()=>{assert.deepEqual(commandForAction("pause"),{commandName:"pause",args:{}});assert.deepEqual(commandForAction("clean_rooms",["1","1","2"]),{commandName:"clean_rooms",args:{room_ids:["1","2"]}});assert.throws(()=>commandForAction("clean_rooms",[]),/Select/);assert.throws(()=>commandForAction("factory_reset"),/Unsupported/);});
test("covers lifecycle and presentation states",()=>{for(const status of["loading","live","stale","offline","reconnecting","denied","error"])assert.equal(normalizeStatus(status),status);assert.equal(normalizeStatus("unknown"),"error");const source=readFileSync(new URL("../src/widget.js",import.meta.url),"utf8");for(const token of["host.executeCommand","tabindex=\"0\"","keydown","focus-visible","@media(max-width:420px)","color-scheme:light dark","prefers-reduced-motion","localization?.direction"])assert.ok(source.includes(token),token);});
