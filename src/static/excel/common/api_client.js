"use strict";

(function () {
    var apiBase = window.location.pathname.split("/static/excel/")[0];

    var sessionPromise;

    async function fetchJson(path, options) {
        var response;
        try {
            response = await fetch(apiBase + path, options);
        } catch (error) {
            if (error.name === "AbortError") throw error;
            throw new Error("서버에 연결하지 못했습니다. 연결 상태를 확인하고 다시 시도하세요.");
        }
        var data = await response.json().catch(function () { return null; });
        if (!response.ok) {
            // 업무·입력 오류 문구는 서버가 결정하고, 프론트는 그대로 표시한다.
            var detail = data && typeof data.detail === "string" && data.detail.trim()
                ? data.detail
                : "서버 요청에 실패했습니다. 잠시 후 다시 시도하세요. (HTTP " + response.status + ")";
            var error = new Error(detail);
            error.status = response.status;
            error.failed = !!(data && data.failed === true);
            throw error;
        }
        if (!data || typeof data !== "object") {
            throw new Error("서버 응답을 읽지 못했습니다. 다시 시도하세요.");
        }

        return data;
    }

    async function requestJson(path, options) {
        if (!sessionPromise) {
            sessionPromise = fetchJson("/sessions", {method: "POST", cache: "no-store"}).then(function (data) {
                if (typeof data.session_id !== "string" || !data.session_id) {
                    throw new Error("작업창 세션을 시작하지 못했습니다. 다시 시도하세요.");
                }
                return data.session_id;
            }).catch(function (error) {
                sessionPromise = null;
                throw error;
            });
        }
        var headers = new Headers(options && options.headers);
        headers.set("X-Session-ID", await sessionPromise);
        return fetchJson(path, Object.assign({}, options, {headers: headers}));
    }

    var requestSequence = 0;
    function newRequestId() {
        // 작업창별 서버 난수 키와 순번으로 네트워크 왕복 없이 UUID 난수 비트를 얻는다.
        var key = document.getElementById("request-id-key").getAttribute("content");
        if (!/^[0-9a-f]{64}$/.test(key)) throw new Error("요청 ID를 준비하지 못했습니다. 작업창을 새로고침하세요.");
        var bytes = window.sha256.hmac.array(key, String(++requestSequence)).slice(0, 16);
        bytes[6] = (bytes[6] & 15) | 64;
        bytes[8] = (bytes[8] & 63) | 128;

        var hex = Array.from(bytes, function (value) {
            return value.toString(16).padStart(2, '0');
        }).join('');

        return hex.slice(0, 8) + '-' +
            hex.slice(8, 12) + '-' +
            hex.slice(12, 16) + '-' +
            hex.slice(16, 20) + '-' +
            hex.slice(20);
    }

    window.apiClient = { requestJson: requestJson, newRequestId: newRequestId };
})();
