import express from "express";
import { buildConfigRemoveResponse } from "piphi-runtime-kit-node";
import { deconfigureGPSDevice, InvalidRemovalTarget } from "../../lib/gps.js";
export const router = express.Router();
router.post("/deconfigure", async (req, res) => {
    const container = req.header("X-Container-Id");
    const integration = req.header("X-Integration-Id");
    let result;
    try {
        result = await deconfigureGPSDevice(req.body, {
            ...(container !== undefined && { container_id: container }),
            ...(integration !== undefined && { integration_id: integration }),
        });
    }
    catch (error) {
        if (!(error instanceof InvalidRemovalTarget))
            throw error;
        return res.status(400).json({ ok: false, error: "Invalid GPS deconfigure target" });
    }
    res.json({
        ...buildConfigRemoveResponse({
            configId: result.configId,
            removed: Boolean(result.removed),
        }),
        removed_count: result.removed ?? 0,
    });
});
