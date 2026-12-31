# Wake-on-LAN (WoL) Notes — Safe PowerShell Usage

WinAI-OS does **not** enable or broadcast Wake-on-LAN automatically. These notes document safe manual setup for the Dell G15 5530 workstation if desired in a later milestone.

## Security Considerations

- Standard Wake-on-LAN magic packets (UDP ports 7/9) are **unauthenticated Layer-2 broadcasts**. Restrict use strictly to a trusted private LAN or VPN segment.
- Do **not** expose UDP 7/9 via router port forwarding.
- Never store Wi-Fi/router/NIC management passwords inside scripts or WinAI-OS config files.

## BIOS / NIC Prerequisites

1. Verify AC power is connected (most laptops disable WoL on battery).
2. Enable **Wake on LAN** in BIOS Power Management (Ethernet NIC only; most Wi-Fi adapters do not support S5 WoL).
3. In Windows Device Manager, under the Ethernet adapter's **Power Management** tab, check *Allow this device to wake the computer* and *Only allow a magic packet to wake the computer*.

## Safe Inspection Commands (Read-Only)

```powershell
# Inspect active network adapters and MAC addresses (no changes made)
Get-NetAdapter | Where-Object Status -eq "Up" | Format-Table Name, InterfaceDescription, MacAddress

# Inspect wake-armed devices
powercfg /devicequery wake_armed
```

## Example Magic Packet Helper (Manual Use Only)

```powershell
function Send-WinAiWolPacket {
    param([Parameter(Mandatory)][string]$MacAddress)
    $Hex = ($MacAddress -replace '[:\-]', '')
    if ($Hex -notmatch '^[0-9A-Fa-f]{12}$') {
        throw "Invalid MAC address format."
    }
    $MacBytes = for ($i = 0; $i -lt 12; $i += 2) { [Convert]::ToByte($Hex.Substring($i, 2), 16) }
    $Packet = ([byte[]](@(0xFF) * 6)) + ($MacBytes * 16)
    $Client = New-Object System.Net.Sockets.UdpClient
    try {
        $Client.EnableBroadcast = $true
        [void]$Client.Send($Packet, $Packet.Length, '255.255.255.255', 9)
    } finally {
        $Client.Close()
    }
}
```
