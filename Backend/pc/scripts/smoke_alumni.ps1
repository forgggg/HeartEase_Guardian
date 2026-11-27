# Pengcheng Module 1 - alumni knowledge base: smoke test against a RUNNING server.
#
# NOTE: keep this file pure ASCII (English only). Windows PowerShell 5.1 reads
# .ps1 files without BOM as the system ANSI codepage, which corrupts UTF-8 text.
#
# Usage (start the server first, in another PowerShell window):
#   cd Backend\pc
#   .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
#
#   cd Backend\pc
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_alumni.ps1
#   (or with a custom address: ... -File .\scripts\smoke_alumni.ps1 -BaseUrl http://127.0.0.1:8000)
#
# Covers: search / filters / pagination, detail + 404, 4.1 match ranking and
# evidence, permissions (403), 404, CRUD lifecycle as career role, duplicate
# 409, audit trail.
# All checks green -> prints ALL PASS, exit code 0. Any failure -> FAIL details, exit code 1.
#
# Note: create/patch/delete only affect the in-memory store of the running
# process; restarting the server resets to the data/mock/alumni.json seed.

param([string]$BaseUrl = "http://127.0.0.1:8000")

$ErrorActionPreference = "Stop"
$script:failures = 0
$teacher = @{ "X-User-Id" = "teacher_001" }
$student = @{ "X-User-Id" = "student_001" }
$career  = @{ "X-User-Id" = "career_001" }

function Check([string]$name, [bool]$cond, [string]$detail = "") {
    if ($cond) { Write-Output "PASS  $name" }
    else { Write-Output "FAIL  $name   $detail"; $script:failures++ }
}

function Get-Json([string]$path, $headers = @{}) {
    return Invoke-RestMethod -Uri "$BaseUrl$path" -Headers $headers
}

function Call-Status([string]$method, [string]$path, $headers, [string]$body = "") {
    try {
        $params = @{ Uri = "$BaseUrl$path"; Method = $method; Headers = $headers }
        if ($body) {
            $params.ContentType = "application/json; charset=utf-8"
            $params.Body = $body
        }
        Invoke-RestMethod @params | Out-Null
        return 200
    }
    catch {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        throw
    }
}

Write-Output "== smoke test against $BaseUrl =="

# 1. health
$h = Get-Json "/health"
Check "health ok" ($h.status -eq "ok")

# 2. list: 16 seeded records, sorted by grad_year desc
$all = Get-Json "/alumni" $teacher
Check "list total = 16" ($all.total -eq 16)
Check "sorted by grad_year desc" ((($all.items | ForEach-Object { $_.grad_year }) -join ",") -eq (($all.items | ForEach-Object { $_.grad_year } | Sort-Object -Descending) -join ","))

# 3. keyword / filter / pagination
$q1 = Get-Json "/alumni?q=201610700001" $teacher
Check "search by id" ($q1.total -eq 1 -and $q1.items[0].name.Length -gt 0)
$q2 = Get-Json "/alumni?destination_type=%E5%8D%87%E5%AD%A6" $teacher
Check "filter destination_type=postgraduate -> 3" ($q2.total -eq 3)
$q3 = Get-Json "/alumni?grad_year=2020&limit=3&offset=0" $teacher
Check "pagination" ($q3.total -eq 5 -and $q3.items.Count -eq 3)

# 4. detail and 404
$d = Get-Json "/alumni/201610700001" $teacher
Check "detail has destinations+tags" ($d.destinations.Count -ge 1 -and $d.tags.Count -ge 1 -and $d.skills.Count -ge 1)
Check "detail 404" ((Call-Status "GET" "/alumni/not-exist" $teacher) -eq 404)

# 5. 4.1 similar-case match: ranking, evidence, traceability, determinism
$m = Get-Json "/alumni/match/202210700001?top_n=5" $teacher
$scores = @($m.matches | ForEach-Object { $_.score })
$sorted = @($scores | Sort-Object -Descending)
Check "match returns 5 cases" ($m.matches.Count -eq 5)
Check "match scores sorted desc" (($scores -join ",") -eq ($sorted -join ","))
Check "top case is 201610700001 with score>=80" ($m.matches[0].alumni.id -eq "201610700001" -and $m.matches[0].score -ge 80)
$dimOk = $true
foreach ($case in $m.matches) {
    if ($case.dimensions.Count -ne 5) { $dimOk = $false }
    foreach ($dim in $case.dimensions) { if (-not $dim.name -or -not $dim.evidence) { $dimOk = $false } }
    if (-not $case.summary -or $case.alumni.destinations.Count -lt 1) { $dimOk = $false }
    if (($case.dimensions | Measure-Object -Property score -Sum).Sum -ne $case.score) { $dimOk = $false }
}
Check "every case has 5 dimensions with evidence + traceable destination" $dimOk
$m2 = Get-Json "/alumni/match/202210700001?top_n=3" $teacher
$m3 = Get-Json "/alumni/match/202210700001?top_n=3" $teacher
Check "match is deterministic" (($m2 | ConvertTo-Json -Depth 10) -eq ($m3 | ConvertTo-Json -Depth 10))
Check "match unknown student 404" ((Call-Status "GET" "/alumni/match/999" $teacher) -eq 404)

# 6. permissions
Check "student forbidden on other's match (403)" ((Call-Status "GET" "/alumni/match/202210700002" $student) -eq 403)
$writeBody = '{"name":"Smoke Test Student","major":"Computer Science"}'
Check "counselor cannot create (403)" ((Call-Status "POST" "/alumni" $teacher $writeBody) -eq 403)
Check "student cannot patch (403)" ((Call-Status "PATCH" "/alumni/201610700001" $student '{"note":"x"}') -eq 403)
Check "student cannot delete (403)" ((Call-Status "DELETE" "/alumni/201610700001" $student) -eq 403)

# 7. CRUD lifecycle as career role
$createBody = '{"name":"Smoke Test Student","major":"Computer Science","grad_year":"2022","gpa":3.4,"skills":["Java","Spring Boot"],"tags":["backend","Java"],"destinations":[{"type":"\u5c31\u4e1a","organization":"Test Corp","position":"Java Backend Engineer","city":"XiAn"}]}'
$created = Invoke-RestMethod -Uri "$BaseUrl/alumni" -Method Post -Headers $career -ContentType "application/json; charset=utf-8" -Body $createBody
Check "create returns alu_ id" ($created.id -like "alu_*")
Check "create sets created_by=career_001" ($created.created_by -eq "career_001")
Check "new record searchable" ((Get-Json "/alumni?q=Smoke" $teacher).total -ge 1)

$dupStatus = Call-Status "POST" "/alumni" $career ('{"id":"201610700001","name":"Dup"}')
Check "duplicate id -> 409" ($dupStatus -eq 409)

$patchBody = '{"name":"Smoke Test Student Renamed","gpa":3.5}'
$patched = Invoke-RestMethod -Uri "$BaseUrl/alumni/$($created.id)" -Method Patch -Headers $career -ContentType "application/json; charset=utf-8" -Body $patchBody
Check "patch updates only given fields" ($patched.name -eq "Smoke Test Student Renamed" -and $patched.gpa -eq 3.5 -and $patched.major -eq "Computer Science")
Check "patch sets updated_by/updated_at" ($patched.updated_by -eq "career_001" -and $patched.updated_at.Length -gt 0)

$del = Invoke-RestMethod -Uri "$BaseUrl/alumni/$($created.id)" -Method Delete -Headers $career
Check "delete ok" ($del.deleted -eq $true)
Check "deleted record 404" ((Call-Status "GET" "/alumni/$($created.id)" $teacher) -eq 404)
Check "delete again 404" ((Call-Status "DELETE" "/alumni/$($created.id)" $career) -eq 404)

# 8. audit trail
Get-Json "/alumni/201610700001" $teacher | Out-Null
$audit = Get-Json "/audit?action=alumni.view&target_id=201610700001" $teacher
Check "audit trail has alumni.view" ($audit.total -ge 1)
Check "student cannot read audit (403)" ((Call-Status "GET" "/audit" $student) -eq 403)

Write-Output ""
if ($script:failures -eq 0) {
    Write-Output "ALL PASS"
    exit 0
}
Write-Output "FAILURES: $script:failures"
exit 1
