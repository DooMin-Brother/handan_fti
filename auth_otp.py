const SPREADSHEET_ID = "16TY9O7ECZ8rMSep3Lz-Fcv0DFM7pXHgSk7XrMP3HrT4";
const SHEET_USERS = "Users";
const SHEET_DOMAINS = "Domains";
const SHEET_OTP = "OTP_Logs";
const ADMIN_EMAIL = "handancity@handancity.co.kr";

const OTP_EXPIRE_MINUTES = 10;   // 인증번호 유효시간 (10분)
const REAUTH_DAYS = 30;          // 재인증 주기 (30일)
const TRIAL_DAYS = 10;           // 일반 무료체험 기간 (10일)

function doPost(e) {
  try {
    const body = JSON.parse(e.postData.contents || "{}");
    const action = String(body.action || "").trim();
    const email = String(body.email || "").trim().toLowerCase();

    if (!email || !email.includes("@")) {
      return jsonOut({ ok: false, message: "올바른 이메일 주소를 입력해 주세요." });
    }

    const ss = SpreadsheetApp.openById(SPREADSHEET_ID);
    const userSheet = getOrCreateSheet(ss, SHEET_USERS, [
      "이메일", "업체명", "연락처", "허용제품", "만료일", "상태", "가입일", "최근인증일"
    ]);
    const domainSheet = getOrCreateSheet(ss, SHEET_DOMAINS, [
      "도메인", "업체명", "허용제품", "만료일", "상태"
    ]);
    const otpSheet = getOrCreateSheet(ss, SHEET_OTP, [
      "이메일", "OTP", "생성시각", "만료시각", "사용여부"
    ]);

    const tz = Session.getScriptTimeZone();
    const now = new Date();
    const todayStr = Utilities.formatDate(now, tz, "yyyy-MM-dd");

    // 1단계: 접속 확인(기존 회원은 즉시 통과) 또는 6자리 OTP 발송
    if (action === "request_access") {
      const userRow = findUserRow(userSheet, email);
      const domainInfo = findDomainInfo(domainSheet, email);

      if (userRow && userRow.status === "차단") {
        return jsonOut({ ok: false, message: "접근이 제한된 계정입니다. 한단제어기술에 문의해 주세요." });
      }

      if (domainInfo) {
        if (domainInfo.status === "차단") {
          return jsonOut({ ok: false, message: "계약이 중지된 도메인입니다. 한단제어기술에 문의해 주세요." });
        }
        if (isExpired(domainInfo.expireDate, todayStr)) {
          return jsonOut({ ok: false, message: "해당 기업 계약 기간이 만료되었습니다. (" + domainInfo.expireDate + ")" });
        }
      }

      // 기존 사용자이고, 유효기간 내 + 최근인증일 30일 이내면 이메일만으로 즉시 진입
      if (userRow) {
        const effectiveExpire = domainInfo ? domainInfo.expireDate : userRow.expireDate;
        const effectiveProducts = domainInfo ? domainInfo.allowedProducts : (userRow.allowedProducts || "HANDAN");

        if (!isExpired(effectiveExpire, todayStr) && isWithinDaysStr(userRow.lastAuthDate, now, tz, REAUTH_DAYS)) {
          return jsonOut({
            ok: true,
            need_otp: false,
            email: email,
            company: domainInfo ? domainInfo.company : userRow.company,
            allowed_products: effectiveProducts,
            expire_date: effectiveExpire,
            message: "인증이 확인되었습니다."
          });
        }
      }

      const otpCode = String(Math.floor(100000 + Math.random() * 900000));
      const otpExpire = new Date(now.getTime() + OTP_EXPIRE_MINUTES * 60 * 1000);

      otpSheet.appendRow([
        email,
        otpCode,
        now.getTime(),
        otpExpire.getTime(),
        "N"
      ]);

      MailApp.sendEmail({
        to: email,
        subject: "[한단제어기술 FTI] 이메일 인증번호 안내 (" + otpCode + ")",
        body:
          "안녕하세요, 한단제어기술 FTI 기술지원 시스템입니다.\n\n" +
          "아래 6자리 인증번호를 화면에 입력해 주세요.\n\n" +
          "▶ 인증번호: " + otpCode + "\n" +
          "▶ 유효시간: " + OTP_EXPIRE_MINUTES + "분 이내\n\n" +
          "※ 본 인증은 보안 및 계정 유효성 확인을 위해 30일마다 1회 자동 진행됩니다."
      });

      return jsonOut({
        ok: true,
        need_otp: true,
        is_new_user: !userRow,
        is_contract_domain: !!domainInfo,
        company_hint: domainInfo ? domainInfo.company : (userRow ? userRow.company : ""),
        message: email + " 주소로 6자리 인증번호를 발송했습니다. 메일함을 확인해 주세요."
      });
    }

    // 2단계: 6자리 OTP 검증 및 Users 기록/갱신
    if (action === "verify_otp") {
      const inputOtp = String(body.otp || "").trim();
      const companyName = String(body.company_name || "").trim();
      const userName = String(body.user_name || "").trim();
      const rawCompany = String(body.company || "").trim();
      const inputCompany = rawCompany || (companyName && userName ? (companyName + " " + userName) : (companyName || userName));
      const inputPhone = String(body.phone || "").trim();

      if (!inputOtp) {
        return jsonOut({ ok: false, message: "6자리 인증번호를 입력해 주세요." });
      }

      const validOtpRow = verifyAndConsumeOtp(otpSheet, email, inputOtp, now.getTime());
      if (!validOtpRow) {
        return jsonOut({ ok: false, message: "인증번호가 일치하지 않거나 만료되었습니다. 다시 요청해 주세요." });
      }

      const domainInfo = findDomainInfo(domainSheet, email);
      const userRow = findUserRow(userSheet, email);

      if (!domainInfo && !userRow) {
        if (!companyName) {
          return jsonOut({ ok: false, message: "회사명을 입력해 주세요." });
        }
        if (!userName) {
          return jsonOut({ ok: false, message: "사용자 이름을 입력해 주세요." });
        }
      }

      let finalCompany = inputCompany || (userRow ? userRow.company : "");
      let finalPhone = inputPhone || (userRow ? userRow.phone : "");
      let finalProducts = "HANDAN";
      let finalExpire = "";
      let finalStatus = "체험";

      if (domainInfo) {
        finalCompany = domainInfo.company || finalCompany;
        finalProducts = domainInfo.allowedProducts || "HANDAN";
        finalExpire = domainInfo.expireDate;
        finalStatus = "계약";
      } else if (userRow) {
        finalProducts = userRow.allowedProducts || "HANDAN";
        finalExpire = userRow.expireDate;
        finalStatus = userRow.status || "체험";
      } else {
        const trialExp = new Date(now.getTime() + TRIAL_DAYS * 24 * 60 * 60 * 1000);
        finalExpire = Utilities.formatDate(trialExp, tz, "yyyy-MM-dd");
        finalStatus = "체험";

        try {
          MailApp.sendEmail(
            ADMIN_EMAIL,
            "[FTI] 신규 10일 무료 체험 인증 완료",
            "이메일: " + email +
            "\n회사명: " + (companyName || "-") +
            "\n사용자 이름: " + (userName || "-") +
            "\n업체명/담당자: " + finalCompany +
            "\n연락처: " + finalPhone +
            "\n만료일: " + finalExpire
          );
        } catch (mailErr) {}
      }

      if (isExpired(finalExpire, todayStr)) {
        return jsonOut({ ok: false, message: "사용 기간이 만료되었습니다. (" + finalExpire + ") 한단제어기술에 문의해 주세요." });
      }

      if (userRow) {
        userSheet.getRange(userRow.rowIndex, 2).setValue(finalCompany);
        userSheet.getRange(userRow.rowIndex, 3).setValue(finalPhone);
        userSheet.getRange(userRow.rowIndex, 4).setValue(finalProducts);
        userSheet.getRange(userRow.rowIndex, 5).setValue(finalExpire);
        userSheet.getRange(userRow.rowIndex, 6).setValue(finalStatus);
        userSheet.getRange(userRow.rowIndex, 8).setValue(todayStr);
      } else {
        userSheet.appendRow([
          email,
          finalCompany,
          finalPhone,
          finalProducts,
          finalExpire,
          finalStatus,
          todayStr,
          todayStr
        ]);
      }

      return jsonOut({
        ok: true,
        email: email,
        company: finalCompany,
        user_name: userName,
        allowed_products: finalProducts,
        expire_date: finalExpire,
        status: finalStatus,
        message: "이메일 인증이 완료되었습니다."
      });
    }

    return jsonOut({ ok: false, message: "지원하지 않는 요청입니다." });
  } catch (err) {
    return jsonOut({ ok: false, message: "서버 오류: " + err.message });
  }
}

// --- 유틸리티 함수 ---

function getOrCreateSheet(ss, name, headers) {
  let sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
    sheet.appendRow(headers);
    return sheet;
  }
  const firstVal = String(sheet.getRange(1, 1).getValue() || "").trim();
  if (!firstVal) {
    sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
  }
  return sheet;
}

function findUserRow(sheet, email) {
  const data = sheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    const rowEmail = String(data[i][0] || "").trim().toLowerCase();
    if (rowEmail === email) {
      return {
        rowIndex: i + 1,
        email: rowEmail,
        company: String(data[i][1] || "").trim(),
        phone: String(data[i][2] || "").trim(),
        allowedProducts: String(data[i][3] || "HANDAN").trim(),
        expireDate: formatDateCell(data[i][4]),
        status: String(data[i][5] || "").trim(),
        joinDate: formatDateCell(data[i][6]),
        lastAuthDate: formatDateCell(data[i][7])
      };
    }
  }
  return null;
}

function findDomainInfo(sheet, email) {
  const parts = email.split("@");
  if (parts.length !== 2) return null;
  const userDomain = parts[1].toLowerCase();

  const data = sheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    const regDomain = String(data[i][0] || "").trim().toLowerCase().replace(/^@/, "");
    if (regDomain && regDomain === userDomain) {
      return {
        domain: regDomain,
        company: String(data[i][1] || "").trim(),
        allowedProducts: String(data[i][2] || "HANDAN").trim(),
        expireDate: formatDateCell(data[i][3]),
        status: String(data[i][4] || "정상").trim()
      };
    }
  }
  return null;
}

function verifyAndConsumeOtp(sheet, email, inputOtp, nowMs) {
  const data = sheet.getDataRange().getValues();
  for (let i = data.length - 1; i >= 1; i--) {
    const rowEmail = String(data[i][0] || "").trim().toLowerCase();
    const rowOtp = String(data[i][1] || "").trim();
    const expireMs = Number(data[i][3] || 0);
    const used = String(data[i][4] || "").trim();

    if (rowEmail === email && used === "N") {
      if (nowMs <= expireMs && rowOtp === inputOtp) {
        sheet.getRange(i + 1, 5).setValue("Y");
        return true;
      }
      return false;
    }
  }
  return false;
}

function formatDateCell(val) {
  if (!val) return "";
  if (val instanceof Date) {
    return Utilities.formatDate(val, Session.getScriptTimeZone(), "yyyy-MM-dd");
  }
  return String(val).trim();
}

function isExpired(expireStr, todayStr) {
  if (!expireStr) return true;
  return expireStr < todayStr;
}

function isWithinDaysStr(lastAuthStr, nowDate, tz, maxDays) {
  if (!lastAuthStr) return false;
  const parts = lastAuthStr.split("-");
  if (parts.length !== 3) return false;
  const y = Number(parts[0]);
  const m = Number(parts[1]) - 1;
  const d = Number(parts[2]);
  if (isNaN(y) || isNaN(m) || isNaN(d)) return false;

  const todayFormatted = Utilities.formatDate(nowDate, tz, "yyyy-MM-dd").split("-");
  const nowUtcMidnight = Date.UTC(Number(todayFormatted[0]), Number(todayFormatted[1]) - 1, Number(todayFormatted[2]));
  const lastUtcMidnight = Date.UTC(y, m, d);
  const diffDays = (nowUtcMidnight - lastUtcMidnight) / (1000 * 60 * 60 * 24);
  return diffDays >= 0 && diffDays <= maxDays;
}

function jsonOut(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}