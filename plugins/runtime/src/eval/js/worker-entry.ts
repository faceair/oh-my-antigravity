import { WorkerCore } from "./worker-core";
import type { Transport, WorkerInbound, WorkerOutbound } from "./worker-protocol";

if (typeof process.send !== "function") {
	throw new Error("js worker-entry: missing Bun IPC channel (process.send)");
}

const sendIpc = process.send.bind(process);

const transport: Transport = {
	send: (msg: WorkerOutbound) => {
		try {
			sendIpc(msg);
		} catch {}
	},
	onMessage: handler => {
		const receive = (data: unknown): void => {
			const msg = data as WorkerInbound;
			// Safe here because worker-entry.ts ALWAYS runs in its own per-session Bun subprocess.
			if ((msg.type === "init" || msg.type === "run") && msg.snapshot?.cwd) {
				try {
					process.chdir(msg.snapshot.cwd);
				} catch {}
			}
			handler(msg);
		};
		process.on("message", receive);
		return () => {
			process.off("message", receive);
		};
	},
	close: () => {
		setTimeout(() => process.exit(0), 0);
	},
};

new WorkerCore(transport);
