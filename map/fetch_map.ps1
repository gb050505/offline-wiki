# Downloads OpenStreetMap data for the Map tab from public Overpass servers (one-time, needs internet).
# Detailed areas get every street; Saudi Arabia nationwide gets main roads, places and key services only.
# Big or dense areas are requested as a grid of tiles (one file each), because the free servers time out on
# large requests. Finished tiles are skipped, so the script can simply be run again after a failure.
# Map data (c) OpenStreetMap contributors, ODbL.
$ErrorActionPreference = 'Continue'
$dir = $PSScriptRoot
$servers = 'https://overpass-api.de/api/interpreter', 'https://overpass.kumi.systems/api/interpreter', 'https://overpass.private.coffee/api/interpreter'

function Detailed([string]$bbox) {
@"
[out:json][timeout:600][maxsize:1000000000];
(
  way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|motorway_link|trunk_link|primary_link|secondary_link|service|track)$"]($bbox);
  way["natural"="coastline"]($bbox);
  nwr["amenity"~"^(hospital|clinic|doctors|pharmacy|police|fire_station|drinking_water|shelter|fuel)$"]($bbox);
  nwr["emergency"~"^(assembly_point|ambulance_station)$"]($bbox);
  nwr["healthcare"~"^(hospital|clinic|centre)$"]($bbox);
  node["place"~"^(city|town|village|suburb|neighbourhood|island)$"]($bbox);
);
out geom tags;
"@
}
function MainRoads([string]$bbox) {
@"
[out:json][timeout:600][maxsize:1000000000];
(
  way["highway"~"^(motorway|trunk|primary|motorway_link|trunk_link)$"]($bbox);
  way["natural"="coastline"]($bbox);
);
out geom tags;
"@
}
function PlacesAndServices([string]$bbox) {
@"
[out:json][timeout:600][maxsize:1000000000];
(
  node["place"~"^(city|town|village)$"]($bbox);
  nwr["amenity"~"^(hospital|clinic|police|fire_station|fuel)$"]($bbox);
  nwr["healthcare"~"^(hospital|clinic|centre)$"]($bbox);
  nwr["emergency"="ambulance_station"]($bbox);
);
out center tags;
"@
}

# Split [south, west, north, east] into tiles of $step degrees; returns "s,w,n,e" strings.
function Tiles([double]$s, [double]$w, [double]$n, [double]$e, [double]$step) {
  for ($lat = $s; $lat -lt $n; $lat += $step) {
    for ($lon = $w; $lon -lt $e; $lon += $step) {
      "{0},{1},{2},{3}" -f $lat, $lon, [math]::Min($lat + $step, $n), [math]::Min($lon + $step, $e)
    }
  }
}

$jobs = [ordered]@{}
$jobs['qatar-osm.json'] = Detailed '24.45,50.70,26.25,51.70'
$i = 0; foreach ($t in Tiles 25.20 49.30 27.30 50.30 0.5) { $i++; $jobs["ksa-east-osm-$i.json"] = Detailed $t }
$i = 0; foreach ($t in Tiles 24.35 46.30 25.10 47.20 0.25) { $i++; $jobs["riyadh-osm-$i.json"] = Detailed $t }
$i = 0; foreach ($t in Tiles 16.0 34.0 32.5 56.0 4.0) { $i++; $jobs["ksa-roads-osm-$i.json"] = MainRoads $t }
$i = 0; foreach ($t in Tiles 16.0 34.0 32.5 56.0 4.0) { $i++; $jobs["ksa-places-osm-$i.json"] = PlacesAndServices $t }

$failed = @()
foreach ($name in $jobs.Keys) {
  $out = Join-Path $dir $name
  if ((Test-Path $out) -and (Get-Item $out).Length -gt 200) { continue }
  $qf = Join-Path $env:TEMP "overpass-$name.txt"
  [IO.File]::WriteAllText($qf, $jobs[$name])
  $ok = $false
  foreach ($attempt in 1..3) {
    foreach ($ep in $servers) {
      $sw = [Diagnostics.Stopwatch]::StartNew()
      & curl.exe -sS --fail --max-time 900 -A 'OfflineArk-map-builder/1.0' -o $out --data-urlencode "data@$qf" $ep 2>$null
      if ($LASTEXITCODE -eq 0 -and (Test-Path $out) -and (Get-Item $out).Length -gt 200 -and -not (Select-String -Path $out -Pattern '"remark"\s*:\s*"runtime error' -Quiet)) {
        "{0}: {1:N1} MB in {2:N0} s" -f $name, ((Get-Item $out).Length / 1MB), $sw.Elapsed.TotalSeconds
        $ok = $true; break
      }
      Remove-Item $out -ErrorAction SilentlyContinue
      Start-Sleep -Seconds 15
    }
    if ($ok) { break }
  }
  if (-not $ok) { "${name}: failed on all servers"; $failed += $name }
}
"FETCH DONE. Failed: " + ($(if ($failed) { $failed -join ', ' } else { 'none' }))
