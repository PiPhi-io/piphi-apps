# Portable native development package

Docker remains the intended default deployment. This optional developer package
is a self-contained folder/ZIP: Node, Mosquitto, runtime DLLs, compiled PiPhi
worker and MQTT JavaScript dependencies. It installs nothing, changes no PATH,
registers no service and does not enable a managed backend.

For a Windows development bundle, the launcher lives at `app/start-native.cmd`:

When preparing staging inputs, copy `scripts/start-native.cmd` to that location
and include it in the assembler's hash/source/license inventory alongside the
compiled modules and complete production `node_modules` closure. It is not
generated or downloaded by the inert assembler.

```text
app\start-native.cmd --help
app\start-native.cmd --state-root C:\private\broker-one --port 1884
```

Supply credentials through the existing private secret-file configuration,
not command-line passwords. The instance root must already be privately
provisioned; the launcher never repairs or overwrites an existing setup. Use a
different root and port for each instance. `--port` explicitly overrides a
process-level `PORT`/`MQTT_PORT`.

The launcher uses the included Node executable, resolves Mosquitto from
`bundle-manifest.json` and checks its pinned file hash. No separate Node or
Mosquitto installation is needed. The manifest is developer-supplied metadata,
not a signature or an independent trust anchor; editing it is not artifact
admission. External-binary development mode remains available.

The staging/ZIP assembler still requires explicit file hashes, public source
URLs and bundled license references. Its `signed`, `runtime_qualified` and
`installable` flags remain false. Local private development builds must not be
presented as redistributable releases: publisher signing, third-party license
closure and PiPhi's redistribution terms remain release work.

The package must contain no private instance state, credentials, certificates
or persistence files. Those remain outside the program folder under the user's
chosen state root. Removing the program folder is not permission to delete
instance data.
