import express from "express";
import { fileURLToPath } from "node:url";
import expressWinston from "express-winston";
import winston from "winston";
import { requireRuntimeAuth } from "./lib/auth.js";
import { GPSCleanupPending } from "./lib/gps.js";
import { validSerialInput } from "./lib/runtime.js";
import { restoreRuntimeConfigs } from "./lib/startup.js";
import { router as healthRouter } from "./routes/health/health.routes.js";
import { uischemaRouter } from "./routes/uischema/uischema.routes.js";
import { router as configRouter } from "./routes/config/config.routes.js";
import { router as discoveryRouter } from "./routes/discovery/router.js";
import { router as deconfigureRouter } from "./routes/deconfigure/deconfigure.routes.js";
import { router as stateRouter } from "./routes/state/state.routes.js";
import { router as entitiesRouter } from "./routes/entities/entities.routes.js";
import { router as diagnosticsRouter } from "./routes/diagnostics/diagnostics.routes.js";
import { router as eventsRouter } from "./routes/events/events.routes.js";
import { router as commandRouter } from "./routes/command/command.routes.js";
export const app = express();
app.use(express.json());
app.use(requireRuntimeAuth);
app.use((req, res, next) => {
    const payload = req.body ?? {};
    const applying = req.method === "POST" && /^\/config\/?$/i.test(req.path);
    const removing = req.method === "POST" && /^\/deconfigure\/?$/i.test(req.path);
    if ((removing && Object.keys(req.query).length > 0) ||
        !validSerialInput(req.query) || !validSerialInput(payload, applying) ||
        (payload.config !== undefined && !validSerialInput(payload.config, removing)) ||
        (Array.isArray(payload.configs) && payload.configs.some((item) => !validSerialInput(item, true)))) {
        res.status(400).json({
            ok: false,
            error: "Invalid GPS serial path or unsupported simulation option",
            ...(applying && {
                errors: [{ type: "field", location: "body", path: "path", msg: "Please select a device before continuing" }],
            }),
        });
        return;
    }
    next();
});
export const logger = winston.createLogger({
    level: "info",
    transports: [
        new winston.transports.Console({
            format: winston.format.combine(winston.format.colorize(), winston.format.timestamp({ format: "YYYY-MM-DD HH:mm:ss" }), winston.format.printf(({ level, message, timestamp }) => {
                return `[${timestamp}] ${level}: ${message}`;
            })),
        }),
    ],
});
app.use(expressWinston.logger({
    winstonInstance: logger,
    meta: false,
    msg: "HTTP {{req.method}} {{req.url}}",
    expressFormat: true,
    colorize: true,
}));
app.use("/health", healthRouter);
app.use(uischemaRouter);
app.use(configRouter);
app.use(discoveryRouter);
app.use(deconfigureRouter);
app.use(stateRouter);
app.use(entitiesRouter);
app.use(diagnosticsRouter);
app.use(eventsRouter);
app.use(commandRouter);
app.use((error, _req, res, next) => {
    if (!(error instanceof GPSCleanupPending))
        return next(error);
    res.status(503).json({ ok: false, retryable: true, error: error.message });
});
if (process.argv[1] === fileURLToPath(import.meta.url)) {
    await restoreRuntimeConfigs();
    const port = Number(process.env.PORT || 3080);
    const managedHost = process.env.PIPHI_RUNTIME_MODE === "managed"
        && process.env.PIPHI_RUNTIME_NETWORK_MODE === "host";
    const server = managedHost ? app.listen(port, "127.0.0.1") : app.listen(port);
    server.once("listening", () => {
        const bound = server.address();
        if (bound && typeof bound !== "string") {
            logger.info(`Server started on ${bound.address}:${bound.port}`);
        }
    });
}
