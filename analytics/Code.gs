/**
 * 디에이치방배 주차 현황 — 방문자 및 동별 통계 백엔드 (Google Apps Script)
 *
 * [설치 방법 — 2분 완료]
 * 1. 구글 드라이브에서 새 스프레드시트 생성 (이름 예: 디에이치방배_주차통계)
 * 2. 상단 메뉴: 확장 프로그램 -> Apps Script 클릭
 * 3. 기본 코드를 모두 지우고 이 파일 내용을 그대로 붙여넣기
 * 4. 아래 ADMIN_KEY 값을 본인만 아는 비밀번호로 변경 후 저장(Ctrl+S)
 * 5. 우측 상단 [배포] -> [새 배포] -> 유형: [웹 앱]
 *    - 다음 사용자 권한으로 실행: 나
 *    - 액세스 권한이 있는 사용자: 모든 사용자
 *    -> [배포] 클릭 후 권한 승인 -> 생성된 웹 앱 URL 복사
 * 6. 프로젝트의 web/stats-config.js 파일에 복사한 URL을 붙여넣고 배포!
 */

const ADMIN_KEY = "dhbangbae2026"; // <-- 본인만 아는 비밀번호로 변경하세요!
const SHEET_NAME = "logs";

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

/**
 * 방문자 로그 기록 (공개 쓰기 전용 — 외부에 어떤 데이터도 반환하지 않음)
 */
function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const data = JSON.parse(raw);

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
      sheet.appendRow([tsKst, dateKst, hourKst, visitorId, eventName, building, zoneId, device]);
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
 * 예: GET <WEB_APP_URL>?key=비밀번호&days=30
 */
function doGet(e) {
  const params = (e && e.parameter) ? e.parameter : {};
  if (params.key !== ADMIN_KEY) {
    return jsonOutput_({ ok: false, error: "unauthorized" });
  }

  const daysParam = parseInt(params.days || "30", 10);
  const sheet = getOrCreateSheet_();
  const lastRow = sheet.getLastRow();

  const now = new Date();
  const todayKst = Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd");

  let cutoffDate = "";
  if (daysParam > 0 && daysParam < 3650) {
    const d = new Date(now.getTime() - (daysParam - 1) * 24 * 60 * 60 * 1000);
    cutoffDate = Utilities.formatDate(d, "Asia/Seoul", "yyyy-MM-dd");
  }

  const totalVisitors = {};
  const todayVisitors = {};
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
    const rows = sheet.getRange(2, 1, lastRow - 1, 8).getValues();
    for (let i = 0; i < rows.length; i++) {
      const dateStr = String(rows[i][1] || "").slice(0, 10);
      const hourStr = String(rows[i][2] || "00").padStart(2, "0");
      const visitorId = String(rows[i][3] || "anon");
      const eventName = String(rows[i][4] || "visit");
      const building = String(rows[i][5] || "ALL");
      const device = String(rows[i][7] || "desktop");

      if (cutoffDate && dateStr < cutoffDate) continue;

      if (eventName === "visit") {
        totalVisits++;
        totalVisitors[visitorId] = true;

        if (!dailyMap[dateStr]) {
          dailyMap[dateStr] = { visits: 0, visitors: {} };
        }
        dailyMap[dateStr].visits++;
        dailyMap[dateStr].visitors[visitorId] = true;

        if (hourlyMap[hourStr] !== undefined) {
          hourlyMap[hourStr]++;
        }

        if (device === "mobile") deviceMap.mobile++;
        else deviceMap.desktop++;

        if (dateStr === todayKst) {
          todayVisits++;
          todayVisitors[visitorId] = true;
        }
      }

      // 동별 통계: 특정 동(101동~129동)이 기록된 모든 이벤트 집계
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
        b.visitors[visitorId] = true;
        if (dateStr === todayKst) {
          b.todayViews++;
          b.todayVisitors[visitorId] = true;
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
