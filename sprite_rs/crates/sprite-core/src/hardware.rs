use chrono::Local;
use serde::{Deserialize, Serialize};
use std::process::Command;
use sysinfo::{Disks, System};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProcessInfo {
    pub name: String,
    pub memory_mb: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HardwareTelemetry {
    pub gpu: String,
    pub vram_used_mb: u64,
    pub vram_total_mb: u64,
    pub gpu_util_pct: u64,
    pub temp_c: u64,
    pub cpu_pct: f32,
    pub ram_total_gb: f64,
    pub ram_used_gb: f64,
    pub ram_avail_gb: f64,
    pub ram_used_pct: f32,
    pub disk_free_gb: f64,
    pub disk_total_gb: f64,
    pub top_processes: Vec<ProcessInfo>,
    pub time: String,
}

fn read_nvidia_smi() -> (String, u64, u64, u64, u64) {
    let output = Command::new("nvidia-smi")
        .args([
            "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
            "--format=csv,noheader,nounits",
        ])
        .output();
    let Ok(out) = output else {
        return ("unavailable".to_string(), 0, 0, 0, 0);
    };
    if !out.status.success() {
        return ("unavailable".to_string(), 0, 0, 0, 0);
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let Some(first_line) = text.lines().next() else {
        return ("unavailable".to_string(), 0, 0, 0, 0);
    };
    let parts: Vec<&str> = first_line.split(',').map(|s| s.trim()).collect();
    let name = parts.first().copied().unwrap_or("GPU").to_string();
    let parse_u64 = |idx: usize| -> u64 {
        parts
            .get(idx)
            .and_then(|s| s.parse::<f64>().ok())
            .map(|v| v.max(0.0) as u64)
            .unwrap_or(0)
    };
    (name, parse_u64(1), parse_u64(2), parse_u64(3), parse_u64(4))
}

/// CPU-only hardware snapshot + read-only `nvidia-smi` probe (allocates 0 MB VRAM).
pub fn read_telemetry() -> HardwareTelemetry {
    let mut sys = System::new_all();
    sys.refresh_memory();
    sys.refresh_cpu_usage();
    let gib = (1024_u64 * 1024 * 1024) as f64;
    let total_ram = sys.total_memory() as f64;
    let used_ram = sys.used_memory() as f64;
    let avail_ram = sys.available_memory() as f64;
    let ram_pct = if total_ram > 0.0 {
        ((used_ram / total_ram) * 100.0) as f32
    } else {
        0.0
    };

    let mut procs: Vec<ProcessInfo> = sys
        .processes()
        .values()
        .map(|p| ProcessInfo {
            name: p.name().to_string_lossy().into_owned(),
            memory_mb: p.memory() / (1024 * 1024),
        })
        .collect();
    procs.sort_by_key(|a| std::cmp::Reverse(a.memory_mb));
    procs.truncate(5);

    let disks = Disks::new_with_refreshed_list();
    let (disk_free, disk_total) = disks
        .iter()
        .find(|d| {
            let m = d.mount_point().to_string_lossy();
            m.starts_with("C:") || m == "/"
        })
        .map(|d| (d.available_space() as f64 / gib, d.total_space() as f64 / gib))
        .unwrap_or((0.0, 0.0));

    let (gpu, vram_used_mb, vram_total_mb, gpu_util_pct, temp_c) = read_nvidia_smi();
    HardwareTelemetry {
        gpu,
        vram_used_mb,
        vram_total_mb,
        gpu_util_pct,
        temp_c,
        cpu_pct: sys.global_cpu_usage(),
        ram_total_gb: (total_ram / gib * 100.0).round() / 100.0,
        ram_used_gb: (used_ram / gib * 100.0).round() / 100.0,
        ram_avail_gb: (avail_ram / gib * 100.0).round() / 100.0,
        ram_used_pct: (ram_pct * 10.0).round() / 10.0,
        disk_free_gb: (disk_free * 10.0).round() / 10.0,
        disk_total_gb: (disk_total * 10.0).round() / 10.0,
        top_processes: procs,
        time: Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
    }
}
