"use strict";

(function () {
    var lastYield = performance.now();
    window.jsonDigest = async function (value) {
        var bytes = new TextEncoder().encode(JSON.stringify(value));
        var hash = window.sha256.create();
        var chunkSize = 256 * 1024;
        for (var start = 0; start < bytes.length; start += chunkSize) {
            hash.update(bytes.subarray(start, start + chunkSize));
            // 작은 복구 블록을 연달아 계산할 때도 작업창에 화면 갱신 기회를 준다.
            if (performance.now() - lastYield >= 8) {
                await new Promise(function (resolve) { setTimeout(resolve, 0); });
                lastYield = performance.now();
            }
        }
        return hash.hex();
    };
})();
