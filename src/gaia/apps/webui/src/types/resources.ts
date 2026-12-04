// ── Resource usage (GET /api/system/resources) ────────────────────────────

/** One CPU, memory, GPU, NPU or network reading; histories are oldest first, one per interval. */
export interface CpuUsage {
    percent: number;
    ghz: number | null;
    history: number[];
}

export interface MemoryUsage {
    used_bytes: number;
    total_bytes: number;
    percent: number;
    history: number[];
}

export interface DeviceUsage {
    id: string;
    name: string;
    kind: 'gpu' | 'npu';
    percent: number;
    memory_used_bytes: number | null;
    history: number[];
}

export interface NetworkUsage {
    id: string;
    /** The connection's name, such as "Ethernet 3". */
    name: string;
    /** The adapter's hardware name. */
    description: string;
    kind: 'ethernet' | 'wifi' | 'network';
    send_bps: number;
    recv_bps: number;
    send_history: number[];
    recv_history: number[];
}

/** Power from a real meter; `source` says what it covers, so figures are never compared across sources. */
export interface PowerUsage {
    watts: number;
    /** `chip`: the processor package's meter. `graphics`: the AMD graphics driver. `battery`: a discharging battery. `system`: a Mac's whole-system input. */
    source: 'chip' | 'graphics' | 'battery' | 'system';
    /** Watts per sample, oldest first; null where there was no reading. */
    history: Array<number | null>;
}

export interface TemperatureUsage {
    /** Degrees where the OS gives them; null on macOS, which gives a level. */
    celsius: number | null;
    level: 'normal' | 'fair' | 'serious' | 'critical' | null;
    /** True while the PC cuts its speed to cool off; null when it can't tell. */
    throttled: boolean | null;
    /** The speed it is held to, in percent of full, where reported. */
    speed_percent: number | null;
    /** `board`: a Windows thermal zone. `cpu`: the processor's own sensor. `system`: macOS's heat level. */
    source: 'board' | 'cpu' | 'system';
    /** Degrees, or the level's index (0 normal … 3 critical), oldest first. */
    history: Array<number | null>;
}

export interface ResourceUsage {
    interval_ms: number;
    /** False until the first sample is in. */
    ready: boolean;
    cpu?: CpuUsage | null;
    memory?: MemoryUsage | null;
    devices?: DeviceUsage[];
    networks?: NetworkUsage[];
    /** Null where this PC has no power reading. */
    power?: PowerUsage | null;
    /** Null where this PC has no temperature reading. */
    temperature?: TemperatureUsage | null;
    /** Null on a PC without a battery. */
    on_battery?: boolean | null;
    /** Why power stopped reading after failing several times in a row. */
    power_error?: string | null;
    /** Why temperature stopped reading after failing several times in a row. */
    temperature_error?: string | null;
    /** Why GPUs and NPUs can't be read, when CPU and memory still can. */
    devices_error?: string | null;
    /** Why network adapters can't be read, when CPU and memory still can. */
    networks_error?: string | null;
    /** Why NPUs can't be read, where they're read apart from GPUs (Linux). */
    npus_error?: string | null;
}
