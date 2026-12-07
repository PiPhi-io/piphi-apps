// PiPhi-owned managed entrypoint. Sign this executable, not upstream node.exe.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;
using System.Text;

internal static class PiphiMqttLauncher {
    private static string Quote(string value) {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char item in value) {
            if (item == '\\') { slashes++; continue; }
            if (item == '"') result.Append('\\', slashes * 2 + 1);
            else result.Append('\\', slashes);
            result.Append(item);
            slashes = 0;
        }
        result.Append('\\', slashes * 2);
        return result.Append('"').ToString();
    }
    public static int Main(string[] args) {
        try {
            string root = Path.GetFullPath(Path.Combine(Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location), ".."));
            var start = new ProcessStartInfo {
                FileName = Path.Combine(root, "bin", "node.exe"),
                Arguments = Quote(Path.Combine(root, "app", "dist", "src", "native-cli.js")),
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
            };
            foreach (string arg in args) start.Arguments += " " + Quote(arg);
            using (var child = Process.Start(start)) {
                Task output = child.StandardOutput.BaseStream.CopyToAsync(Console.OpenStandardOutput());
                Task error = child.StandardError.BaseStream.CopyToAsync(Console.OpenStandardError());
                Task.Run(async () => {
                    try {
                        var input = Console.OpenStandardInput();
                        var buffer = new byte[4096];
                        int count;
                        while ((count = await input.ReadAsync(buffer, 0, buffer.Length)) != 0) {
                            await child.StandardInput.BaseStream.WriteAsync(buffer, 0, count);
                            await child.StandardInput.BaseStream.FlushAsync();
                        }
                        child.StandardInput.Close();
                    } catch (IOException) { } catch (ObjectDisposedException) { }
                });
                child.WaitForExit();
                Task.WaitAll(output, error);
                return child.ExitCode;
            }
        } catch {
            Console.Error.WriteLine("Managed MQTT launcher failed.");
            return 1;
        }
    }
}
