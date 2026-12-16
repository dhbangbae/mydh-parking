/**
 * 디에이치방배 주차 현황 — 방문자 및 동별 통계 백엔드 (Google Apps Script)
 *
 * [업데이트 반영 방법]
 * 1. 구글 시트 -> 확장 프로그램 -> Apps Script 열기
 * 2. 기존 코드를 모두 지우고 이 파일 전체 내용을 붙여넣고 저장(Ctrl+S)
 * 3. 우측 상단 [배포] -> [배포 관리] -> 연필 아이콘(수정) -> 버전: [새 버전] -> [배포] 클릭
 *    (새 버전으로 배포해야 기존 웹 앱 URL 그대로 새 코드가 적용됩니다!)
 */

const ADMIN_KEY = "dhbangbae2026"; // <-- 기존에 설정하신 비밀번호로 맞춰 주세요!
const SHEET_NAME = "logs";

// 통계를 제외할 본인/관리자 IP가 있다면 여기에 추가하세요 (예: ["1.2.3.4"])
const EXCLUDED_IPS = [];

function getOrCreateSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(SHEET_NAME);
  if (!sheet) {
    sheet = ss.insertSheet(SHEET_NAME);
    sheet.appendRow([
      "timestamp",
      "date_kst",
      "hour_kst",
      "visitor_id",
      "event",
      "building",
      "zone_id",
      "device",
      "client_ip",
    ]);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function jsonOutput_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(
    ContentService.MimeType.JSON
  );
}

function normalizeDateCell_(val) {
  if (val instanceof Date) {
    return Utilities.formatDate(val, "Asia/Seoul", "yyyy-MM-dd");
  }
  const s = String(val || "").trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(s)) {
    return s.slice(0, 10);
  }
  const parsed = new Date(s);
  if (!isNaN(parsed.getTime())) {
    return Utilities.formatDate(parsed, "Asia/Seoul", "yyyy-MM-dd");
  }
  return s.slice(0, 10);
}

function normalizeHourCell_(val) {
  if (val instanceof Date) {
    return Utilities.formatDate(val, "Asia/Seoul", "HH");
  }
  const n = parseInt(String(val || "0"), 10);
  if (!isNaN(n) && n >= 0 && n <= 23) {
    return String(n).padStart(2, "0");
  }
  return "00";
}

/**
 * 방문자 로그 기록 (공개 쓰기 전용 — 외부에 어떤 데이터도 반환하지 않음)
 */
function doPost(e) {
  try {
    const raw = e && e.postData && e.postData.contents ? e.postData.contents : "{}";
    const data = JSON.parse(raw);

    const clientIp = String(data.client_ip || "").trim().slice(0, 64);
    if (clientIp && EXCLUDED_IPS.indexOf(clientIp) !== -1) {
      return jsonOutput_({ ok: true, skipped: "excluded_ip" });
    }

    const now = new Date();
    const dateKst = Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd");
    const hourKst = Utilities.formatDate(now, "Asia/Seoul", "HH");
    const tsKst = Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd HH:mm:ss");

    const visitorId = String(data.visitor_id || "anon").slice(0, 64);
    const eventName = String(data.event || "visit").slice(0, 32);
    const building = String(data.building || "ALL").slice(0, 20);
    const zoneId = String(data.zone_id || "").slice(0, 20);
    const device = String(data.device || "unknown").slice(0, 16);

    const lock = LockService.getScriptLock();
    lock.waitLock(5000);
    try {
      const sheet = getOrCreateSheet_();
      // 선행 작은따옴표(')를 붙여 시트가 날짜/숫자로 자동 변환하지 못하게 문자열 그대로 저장
      sheet.appendRow([
        "'" + tsKst,
        "'" + dateKst,
        "'" + hourKst,
        visitorId,
        eventName,
        building,
        zoneId,
        device,
        clientIp,
      ]);
    } finally {
      lock.releaseLock();
    }

    return jsonOutput_({ ok: true });
  } catch (err) {
    return jsonOutput_({ ok: false, error: String(err) });
  }
}

/**
 * 관리자 전용 통계 조회 (ADMIN_KEY 일치 시에만 데이터 반환)
 * 동일 IP(없으면 visitor_id)는 하루 1회 방문으로 중복 제거하여 집계
 */
function doGet(e) {
  const params = e && e.parameter ? e.parameter : {};
  if (params.key !== ADMIN_KEY) {
    return jsonOutput_({ ok: false, error: "unauthorized" });
  }

  const daysParam = parseInt(params.days || "30", 10);
  const sheet = getOrCreateSheet_();
  const lastRow = sheet.getLastRow();
  const lastCol = Math.max(8, sheet.getLastColumn());

  const now = new Date();
  const todayKst = Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd");

  let cutoffDate = "";
  if (daysParam > 0 && daysParam < 3650) {
    const d = new Date(now.getTime() - (daysParam - 1) * 24 * 60 * 60 * 1000);
    cutoffDate = Utilities.formatDate(d, "Asia/Seoul", "yyyy-MM-dd");
  }

  const totalVisitors = {};
  const todayVisitors = {};
  const seenVisitPerDay = {}; // "date|visitorKey" -> true (동일 IP 하루 중복 제거)
  let totalVisits = 0;
  let todayVisits = 0;

  const dailyMap = {}; // date -> { visits, visitors: {} }
  const hourlyMap = {}; // "00".."23" -> count
  for (let h = 0; h < 24; h++) {
    hourlyMap[String(h).padStart(2, "0")] = 0;
  }

  const buildingMap = {}; // "101동" -> { views, visitors: {}, todayViews, todayVisitors: {} }
  const deviceMap = { mobile: 0, desktop: 0 };

  if (lastRow > 1) {
    const rows = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
    for (let i = 0; i < rows.length; i++) {
      const dateStr = normalizeDateCell_(rows[i][1]);
      const hourStr = normalizeHourCell_(rows[i][2]);
      const visitorId = String(rows[i][3] || "anon");
      const eventName = String(rows[i][4] || "visit");
      const building = String(rows[i][5] || "ALL");
      const device = String(rows[i][7] || "desktop");
      const clientIp = lastCol >= 9 ? String(rows[i][8] || "").trim() : "";

      if (clientIp && EXCLUDED_IPS.indexOf(clientIp) !== -1) continue;
      if (cutoffDate && dateStr < cutoffDate) continue;

      // 동일 IP가 있으면 IP를 기준으로 중복 제거, 없으면 visitor_id 사용
      const visitorKey = clientIp ? "ip:" + clientIp : "id:" + visitorId;

      if (eventName === "visit") {
        const dayKey = dateStr + "|" + visitorKey;
        if (!seenVisitPerDay[dayKey]) {
          seenVisitPerDay[dayKey] = true;
          totalVisits++;
          totalVisitors[visitorKey] = true;

          if (!dailyMap[dateStr]) {
            dailyMap[dateStr] = { visits: 0, visitors: {} };
          }
          dailyMap[dateStr].visits++;
          dailyMap[dateStr].visitors[visitorKey] = true;

          if (hourlyMap[hourStr] !== undefined) {
            hourlyMap[hourStr]++;
          }

          if (device === "mobile") deviceMap.mobile++;
          else deviceMap.desktop++;

          if (dateStr === todayKst) {
            todayVisits++;
            todayVisitors[visitorKey] = true;
          }
        }
      }

      // 동별 통계: 특정 동(101동~129동)이 기록된 이벤트 집계 (순 이용자는 동일 IP 중복 제거)
      if (building && building !== "ALL" && building.endsWith("동")) {
        if (!buildingMap[building]) {
          buildingMap[building] = {
            views: 0,
            visitors: {},
            todayViews: 0,
            todayVisitors: {},
          };
        }
        const b = buildingMap[building];
        b.views++;
        b.visitors[visitorKey] = true;
        if (dateStr === todayKst) {
          b.todayViews++;
          b.todayVisitors[visitorKey] = true;
        }
      }
    }
  }

  const daily = Object.keys(dailyMap)
    .sort()
    .map(function (dt) {
      return {
        date: dt,
        visits: dailyMap[dt].visits,
        unique_visitors: Object.keys(dailyMap[dt].visitors).length,
      };
    });

  const buildings = Object.keys(buildingMap)
    .sort(function (a, b) {
      return (parseInt(a, 10) || 0) - (parseInt(b, 10) || 0);
    })
    .map(function (name) {
      const b = buildingMap[name];
      return {
        building: name,
        unique_visitors: Object.keys(b.visitors).length,
        views: b.views,
        today_unique: Object.keys(b.todayVisitors).length,
        today_views: b.todayViews,
      };
    });

  return jsonOutput_({
    ok: true,
    generated_at: Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd HH:mm:ss"),
    today: todayKst,
    days: daysParam,
    summary: {
      total_visits: totalVisits,
      total_unique_visitors: Object.keys(totalVisitors).length,
      today_visits: todayVisits,
      today_unique_visitors: Object.keys(todayVisitors).length,
      mobile_visits: deviceMap.mobile,
      desktop_visits: deviceMap.desktop,
    },
    daily: daily,
    hourly: hourlyMap,
    buildings: buildings,
  });
}
