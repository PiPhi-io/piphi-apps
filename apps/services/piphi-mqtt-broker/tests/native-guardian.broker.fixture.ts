// Own disposable child only; no sockets, secrets or broker impersonation.
setInterval(() => {}, 1000);
process.on("SIGTERM", () => process.exit(0));
