// Disposable child for lifecycle tests, not a broker/authentication simulator.
process.on("message", value => {
  if (value === "stop") process.exit(0);
  if (value === "crash") process.exit(17);
});
process.send?.("ready");
