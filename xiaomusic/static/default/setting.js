// 获取二维码的函数（点击「获取二维码」后再请求并显示）
let qrcodeCountdownTimer = null;
const DEFAULT_QRCODE_EXPIRE_SECONDS = 120;

function stopQRCodeCountdown() {
  if (qrcodeCountdownTimer) {
    clearInterval(qrcodeCountdownTimer);
    qrcodeCountdownTimer = null;
  }
}

function startQRCodeCountdown($qrcodeStatus, $qrcodeImage, expireSeconds) {
  stopQRCodeCountdown();

  let remainSeconds = Number(expireSeconds);
  if (!Number.isFinite(remainSeconds) || remainSeconds <= 0) {
    remainSeconds = DEFAULT_QRCODE_EXPIRE_SECONDS;
  }
  remainSeconds = Math.floor(remainSeconds);

  const updateCountdownText = function () {
    if (remainSeconds <= 0) {
      stopQRCodeCountdown();
      $qrcodeImage.addClass("qrcode-image-hidden");
      $qrcodeStatus.text("二维码已过期，请点击“刷新二维码”重新获取");
      return;
    }
    $qrcodeStatus.text(
      "请使用米家App扫码登录，二维码将在 " + remainSeconds + " 秒后过期"
    );
    remainSeconds -= 1;
  };

  updateCountdownText();
  qrcodeCountdownTimer = setInterval(updateCountdownText, 1000);
}

function fetchQRCode() {
  var $qrcodeImage = $("#qrcode-image");
  var $qrcodeStatus = $("#qrcode-status");
  var $refreshBtn = $("#refresh-qrcode");

  if (!$qrcodeImage.length || !$qrcodeStatus.length) return;
  stopQRCodeCountdown();

  $qrcodeImage.attr("src", "");
  $qrcodeStatus.text("正在生成二维码...");
  $refreshBtn.text("刷新二维码");

  $.get("/api/get_qrcode")
    .done(function (data) {
      if (data.success) {
        if (data.already_logged_in) {
          $qrcodeStatus.text(data.message || "已登录，无需更新");
          $qrcodeImage.addClass("qrcode-image-hidden");
        } else {
          $qrcodeImage.attr("src", data.qrcode_url || "").removeClass("qrcode-image-hidden");
          startQRCodeCountdown($qrcodeStatus, $qrcodeImage, data.expire_seconds);
        }
      } else {
        $qrcodeStatus.text(data.message || "二维码生成失败，请稍后重试");
      }
    })
    .fail(function (xhr) {
      console.error("获取二维码失败:", xhr);
      $qrcodeStatus.text("网络错误，请检查连接");
    });
}

// ============ 网易云二维码登录 ============
let neteaseQrCountdownTimer = null;
let neteaseQrPollTimer = null;
let neteaseQrExpireAt = 0;
let neteaseQrUrl = "";

function stopNeteaseQrTimers() {
  if (neteaseQrCountdownTimer) {
    clearInterval(neteaseQrCountdownTimer);
    neteaseQrCountdownTimer = null;
  }
  if (neteaseQrPollTimer) {
    clearInterval(neteaseQrPollTimer);
    neteaseQrPollTimer = null;
  }
}

function escapeHtml(text) {
  return String(text || "").replace(/[&<>"']/g, function (ch) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
  });
}

function loadNeteaseAccount() {
  const $status = $("#netease-account-status");
  if (!$status.length) return;
  $status.text("正在检查登录状态...");
  $.ajax({
    url: "/api/netease/status",
    type: "GET",
    timeout: 8000,
    cache: false,
  })
    .done(function (data) {
      if (data && data.logged_in && data.account) {
        const nickname = escapeHtml(data.account.nickname || "网易云用户");
        $status.html("已登录：<strong>" + nickname + "</strong>（正在使用本机保存的网易云 Cookie）");
      } else if (data && data.expired) {
        $status.text("登录已过期，请重新扫码登录");
      } else {
        $status.text("未登录，请扫码登录网易云");
      }
    })
    .fail(function () {
      $status.text("获取网易云登录状态失败");
    });
}

function loadTopNeteaseAccount(showLoading) {
  const $status = $("#netease-account-top-status");
  if (!$status.length) return;
  if (showLoading) $status.text("正在获取网易云账号...");
  $.ajax({
    url: "/api/netease/status",
    type: "GET",
    timeout: 8000,
    cache: false,
  })
    .done(function (data) {
      if (data && data.logged_in && data.account) {
        const nickname = escapeHtml(data.account.nickname || "网易云用户");
        const uid = data.account.userId ? "（UID " + escapeHtml(String(data.account.userId)) + "）" : "";
        $status.html("已登录：<strong>" + nickname + "</strong>" + uid);
      } else if (data && data.expired) {
        $status.text("网易云登录已过期，请重新扫码登录");
      } else {
        $status.text("未登录网易云，请在下方“网易云二维码登录”中扫码");
      }
    })
    .fail(function () {
      $status.text("获取网易云账号失败");
    });
}

let voiceLogTimer = null;
let voiceLogPaused = false;

function humanizeVoiceLogs(lines) {
  const out = [];
  let lastPlayName = "";
  let lastStreamKey = "";
  let lastNeteaseKey = "";
  const decode = (s) => {
    try {
      return decodeURIComponent(s);
    } catch (e) {
      return s;
    }
  };
  const getTime = (line) => {
    const m = line.match(/^\[\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2})\]/);
    return m ? m[1] : "";
  };
  const getMsg = (line) => {
    const m = line.match(
      /^\[[^\]]+\]\s*\[[^\]]+\]\s*\[[^\]]+\]\s*[^\s:]*(?::\d+)?:\s*(.*)$/
    );
    return m ? m[1] : line;
  };
  const add = (line, tag, text) => {
    out.push(`[${getTime(line)}] ${tag} ${text}`);
  };
  const prettyName = (name) =>
    String(name || "")
      .replace(/^[0-9a-fA-F]{8}_/, "")
      .replace(/\s_\s/g, " / ");

  for (const line of lines) {
    if (/GET \/api\/voice-logs/.test(line)) continue;

    const stream = line.match(
      /"GET (\/music\/[^ ]+|\/proxy\/music\?[^ ]+|\/api\/proxy\/[^ ]*) HTTP\/1\.1" (\d+)/
    );
    if (stream) {
      const path = stream[1];
      if (path.indexOf("/api/proxy/") === 0) continue;
      if (path === lastStreamKey) continue;
      lastStreamKey = path;
      if (path.indexOf("/proxy/music") === 0) {
        add(line, "【音箱】", "开始拉取网易云代理音频流");
      } else if (path.indexOf("/music/tmp/") === 0) {
        add(line, "【音箱】", "开始拉取语音提示音");
      } else {
        add(
          line,
          "【音箱】",
          "开始拉取音频：" + decode(path).replace(/^\/music\//, "")
        );
      }
      continue;
    }

    const msg = getMsg(line);
    let m;
    if ((m = msg.match(/收到消息:(.*?) 控制面板:/))) {
      lastNeteaseKey = "";
      lastStreamKey = "";
      lastPlayName = "";
      add(line, "【小爱】", `听到用户说：${m[1]}`);
      continue;
    }
    if ((m = msg.match(/小爱对话记录 query:(.*?) answer:(.*?) did:/))) {
      const answer = (m[2] || "").trim();
      if (answer) add(line, "【小爱】", `小爱原回答：${answer}`);
      continue;
    }
    if ((m = msg.match(/匹配到指令\. opkey:(.*?) opvalue:(.*?) oparg:(.*)/))) {
      add(
        line,
        "【指令】",
        `匹配到“${m[1].trim()}”指令，内容：${m[3].trim() || "（无参数）"}`
      );
      continue;
    }
    if (msg.indexOf("未匹配到指令") >= 0) {
      add(line, "【指令】", "不是点歌指令，交给小爱自己回答");
      continue;
    }
    if (msg.indexOf("播放类指令: 先搜索/准备歌曲") >= 0) {
      add(line, "【流程】", "先搜索并准备歌曲，准备好后再打断小爱");
      continue;
    }
    if ((m = msg.match(/AI提取开始: keyword=(.*?) model=(.*)/))) {
      add(line, "【AI】", `调用 AI 解析：“${m[1]}”（模型：${m[2]}）`);
      continue;
    }
    if ((m = msg.match(/AI提取耗时:\s*([\d.]+) ms/))) {
      add(line, "【AI】", `AI 返回耗时：${m[1]} ms`);
      continue;
    }
    if ((m = msg.match(/AI提取到的信息:\s*(.*)/))) {
      add(line, "【AI】", `AI 解析结果：${m[1]}`);
      continue;
    }
    if (msg.indexOf("AI提取无结果") >= 0) {
      add(line, "【AI】", "AI 没有解析出结果，回退传统解析");
      continue;
    }
    if (/AI提取报错|Music command analysis failed|API call failed|Error calling API/.test(msg)) {
      add(line, "【AI】", `AI 调用失败：${msg}`);
      continue;
    }
    if ((m = msg.match(/小爱原生解析: (.*)/))) {
      add(line, "【小爱】", `小爱原生识别到歌曲：${m[1]}`);
      continue;
    }
    if ((m = msg.match(/AI与小爱比对: (.*)/))) {
      add(line, "【AI比对】", m[1]);
      continue;
    }
    if ((m = msg.match(/以AI为主采用搜索词: (.*)/))) {
      add(line, "【AI】", `以 AI 为主，采用 AI 搜索词：“${m[1]}”`);
      continue;
    }
    if ((m = msg.match(/AI无结果，回退原始口令搜索: (.*)/))) {
      add(line, "【AI】", `AI 没解析出结果，回退原始口令：“${m[1]}”`);
      continue;
    }
    if ((m = msg.match(/采用AI解析结果作为搜索词: (.*)/))) {
      add(line, "【网易云】", `采用 AI 解析结果搜索：“${m[1]}”`);
      continue;
    }
    if ((m = msg.match(/AI无结果，采用小爱原生解析搜索词: (.*)/))) {
      add(line, "【网易云】", `AI 无结果，采用小爱原生解析搜索：“${m[1]}”`);
      continue;
    }
    if ((m = msg.match(/AI测试: (.*)/))) {
      add(line, "【AI】", `AI 测试：${m[1]}`);
      continue;
    }
    if (
      (m = msg.match(
        /网易云语音点歌解析: 歌手【(.*?)】\((\d+)\) 最热门歌曲 -> (.*?) \(id=(\d+)\)/
      ))
    ) {
      const key = `artist:${m[1]}:${m[4]}`;
      if (key !== lastNeteaseKey) {
        lastNeteaseKey = key;
        add(line, "【网易云】", `调用网易云搜索歌手：“${m[1]}”`);
        add(line, "【网易云】", `搜索结果：热门歌曲《${m[3]}》（ID: ${m[4]}）`);
      }
      continue;
    }
    if (
      (m = msg.match(
        /网易云语音点歌解析: 关键词【(.*?)】 -> (.*?) \(id=(.*?)\)/
      ))
    ) {
      const key = `kw:${m[1]}:${m[3]}`;
      if (key !== lastNeteaseKey) {
        lastNeteaseKey = key;
        add(line, "【网易云】", `调用网易云搜索：“${m[1]}”`);
        add(line, "【网易云】", `搜索结果：《${m[2]}》（ID: ${m[3]}）`);
      }
      continue;
    }
    if ((m = msg.match(/网易云优先命中: (.*?) \((\d+)\)，播放名: (.*)/))) {
      lastPlayName = prettyName(m[3] || m[1]);
      add(line, "【网易云】", `确定播放版本：${m[1]}，播放名：${lastPlayName}`);
      continue;
    }
    if (msg.indexOf("周杰伦本地优先命中") >= 0) {
      add(line, "【本地】", `周杰伦歌曲优先使用本地文件：${msg.replace(/^.*?query=/, "")}`);
      continue;
    }
    if ((m = msg.match(/网易云未匹配到歌曲，回退本地搜索: query=(.*)/))) {
      add(line, "【网易云】", `没有搜到“${m[1]}”，改为搜索本地`);
      continue;
    }
    if ((m = msg.match(/网易云未匹配到歌曲，回退默认搜索源: (.*)/))) {
      add(line, "【网易云】", `没有搜到“${m[1]}”，回退默认下载源`);
      continue;
    }
    if (msg.indexOf("网易云未登录") >= 0) {
      add(line, "【网易云】", "未登录网易云，回退默认下载源");
      continue;
    }
    if (/网易云歌手热歌解析失败|网易云歌曲搜索失败|网易云音频下载失败|网易云语音点歌下载异常|网易云取流失败/.test(msg)) {
      add(line, "【网易云】", `出错了：${msg}`);
      continue;
    }
    if (msg.indexOf("过滤不匹配的本地候选") >= 0) {
      add(line, "【本地】", "过滤掉不匹配的旧本地缓存文件");
      continue;
    }
    if ((m = msg.match(/多个本地候选指向同一首，自动选择并直接播放: (.*?) \(候选/))) {
      add(line, "【本地】", `发现多个重复本地条目，自动选择：${m[1]}`);
      continue;
    }
    if ((m = msg.match(/play_internal\. 搜索关键词:(.*?) 匹配数量:(\d+)/))) {
      if (!lastPlayName) lastPlayName = prettyName(m[1]);
      if (m[2] === "0") {
        add(line, "【本地】", `本地没有现成文件，准备下载：“${m[1]}”`);
      } else {
        add(line, "【本地】", `本地匹配到 ${m[2]} 个候选：${m[1]}`);
      }
      continue;
    }
    if ((m = msg.match(/正在下载中 (.*?) (.*)/))) {
      add(line, "【下载】", `开始下载：${m[1]}`);
      continue;
    }
    if ((m = msg.match(/复用已解析的网易云结果，不再重复搜索: (.*)/))) {
      add(line, "【下载】", `直接复用已解析结果下载，不再重复搜索：${m[1]}`);
      continue;
    }
    if ((m = msg.match(/网易云语音点歌下载完成: (.*?) -> (.*?) \((.*?)\)/))) {
      add(line, "【下载】", `网易云下载完成：《${m[2]}》，文件：${m[3]}`);
      continue;
    }
    if (/download cmd/.test(msg)) {
      add(line, "【下载】", `开始执行下载：${msg.replace(/^.*download cmd[:：]?\s*/, "")}`);
      continue;
    }
    if (msg.indexOf("force_stop_xiaoai player_pause") >= 0) continue;
    if (msg.indexOf("force_stop_xiaoai player_stop") >= 0) {
      add(line, "【截断】", "暂停小爱原生回答/播放，准备切歌");
      continue;
    }
    if ((m = msg.match(/cur_music (.*)/))) {
      lastPlayName = m[1];
      continue;
    }
    if ((m = msg.match(/发送指令给小爱，开始播放: (.*)/))) {
      lastStreamKey = "";
      const link = m[1].trim();
      let playTitle = lastPlayName;
      if (!playTitle) {
        let base = decode(link).split("/").pop().split("?")[0];
        base = base.replace(/\.(mp3|flac|m4a|wav)$/i, "");
        playTitle = prettyName(base) || "当前歌曲";
      }
      add(line, "【播放】", `播放歌曲：${playTitle}`);
      add(line, "【播放】", `播放链接：${link}`);
      continue;
    }
    if ((m = msg.match(/【(.*?)】已经开始播放了/))) {
      add(line, "【播放】", `已开始播放：《${prettyName(lastPlayName || m[1])}》`);
      continue;
    }
    if ((m = msg.match(/获取音乐时长耗时: (.*?) 秒/))) {
      add(line, "【播放】", `读取歌曲时长耗时：${m[1]} 秒`);
      continue;
    }
    if (msg.indexOf("开始播放下一首") >= 0) {
      add(line, "【播放】", "开始切到下一首");
      continue;
    }
    if (/播放失败|探路超时|资源无效|自动跳过|播放指令发送失败/.test(msg)) {
      add(line, "【异常】", msg);
      continue;
    }
    if ((m = msg.match(/搜索关键字(.*)/))) {
      add(line, "【搜索】", `搜索关键词：${m[1].replace(/^[:：\s]+/, "")}`);
      continue;
    }
  }
  return out;
}

function loadVoiceLogs(showStatus) {
  const $content = $("#voice-log-content");
  const $status = $("#voice-log-status");
  if (!$content.length) return;
  $.ajax({
    url: "/api/voice-logs",
    type: "GET",
    data: { limit: 300 },
    timeout: 8000,
    cache: false,
  })
    .done(function (data) {
      if (!data || !data.success) {
        $status.text("日志加载失败：" + ((data && data.error) || "未知错误"));
        return;
      }
      const lines = data.lines || [];
      const readable = humanizeVoiceLogs(lines);
      const text = readable.length
        ? readable.join("\n")
        : "暂无小爱对话 / AI 解析 / 推流日志";
      const el = $content.get(0);
      const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 50;
      $content.text(text);
      if (nearBottom || showStatus) el.scrollTop = el.scrollHeight;
      $status.text(
        "更新于 " + (data.updated_at || "") + " · 共 " + readable.length + " 步"
      );
    })
    .fail(function () {
      $status.text("日志加载失败");
    });
}

function startVoiceLogTimer() {
  if (voiceLogTimer) clearInterval(voiceLogTimer);
  voiceLogTimer = setInterval(function () {
    if (!voiceLogPaused) loadVoiceLogs(false);
  }, 2000);
}

function fetchNeteaseQRCode() {
  const $image = $("#netease-qrcode-image");
  const $status = $("#netease-qrcode-status");
  const $btn = $("#refresh-netease-qrcode");
  const $linkWrap = $("#netease-qrcode-link-wrap");
  const $link = $("#netease-qrcode-link");
  if (!$image.length || !$status.length) return;

  stopNeteaseQrTimers();
  neteaseQrUrl = "";
  $image.attr("src", "").addClass("qrcode-image-hidden");
  $linkWrap.hide();
  $link.attr("href", "#").text("");
  $status.data("scanned", false).text("正在生成网易云登录二维码...");
  $btn.text("刷新网易云二维码").prop("disabled", true);

  $.get("/api/netease/qrcode/create")
    .done(function (data) {
      $btn.prop("disabled", false);
      if (!data || !data.success) {
        $status.text((data && data.message) || "网易云二维码生成失败，请稍后重试");
        return;
      }
      const unikey = data.unikey;
      const expireSeconds = Number(data.expire_seconds) || 240;
      neteaseQrExpireAt = Date.now() + expireSeconds * 1000;
      neteaseQrUrl = data.qr_url || "";
      $image.attr("src", data.qr_image || "").removeClass("qrcode-image-hidden");
      if (neteaseQrUrl) {
        $link.attr("href", neteaseQrUrl).text(neteaseQrUrl);
        $linkWrap.show();
      } else {
        $linkWrap.hide();
      }
      $status.text("请使用网易云音乐 App 扫码，或打开/复制下方授权链接确认，二维码将在 " + expireSeconds + " 秒后过期");

      neteaseQrCountdownTimer = setInterval(function () {
        const remain = Math.max(0, Math.floor((neteaseQrExpireAt - Date.now()) / 1000));
        if (remain <= 0) {
          stopNeteaseQrTimers();
          $image.addClass("qrcode-image-hidden");
          $linkWrap.hide();
          $status.text("网易云二维码已过期，请点击“刷新网易云二维码”重新获取");
          return;
        }
        if (remain > 1 && !$status.data("scanned")) {
          $status.text("请使用网易云音乐 App 扫码，或打开/复制授权链接确认，剩余 " + remain + " 秒");
        }
      }, 1000);

      neteaseQrPollTimer = setInterval(function () {
        if (Date.now() > neteaseQrExpireAt) {
          stopNeteaseQrTimers();
          return;
        }
        $.get("/api/netease/qrcode/check", { unikey: unikey })
          .done(function (res) {
            if (!res) return;
            if (!res.success) {
              $status.text(res.message || "检查扫码状态失败");
              return;
            }
            const code = Number(res.code);
            if (code === 800) {
              stopNeteaseQrTimers();
              $image.addClass("qrcode-image-hidden");
              $linkWrap.hide();
              $status.text("二维码已过期，请点击“刷新网易云二维码”重新获取");
            } else if (code === 801) {
              $status.data("scanned", false).text("等待扫码或打开授权链接确认...");
            } else if (code === 802) {
              $status.data("scanned", true).text("已扫码，请在网易云音乐 App 中确认登录");
            } else if (code === 803) {
              stopNeteaseQrTimers();
              $image.addClass("qrcode-image-hidden");
              $linkWrap.hide();
              if (res.logged_in) {
                const name = res.account && res.account.nickname ? "：" + escapeHtml(res.account.nickname) : "";
                $status.text("网易云登录成功" + name);
                loadNeteaseAccount();
              } else {
                $status.text(res.message || "网易云登录未完成");
              }
            }
          });
      }, 2000);
    })
    .fail(function () {
      $btn.prop("disabled", false);
      $status.text("网络错误，无法获取网易云二维码");
    });
}

function logoutNetease() {
  const $status = $("#netease-qrcode-status");
  $.ajax({
    url: "/api/netease/logout",
    type: "POST",
  })
    .done(function (data) {
      stopNeteaseQrTimers();
      neteaseQrUrl = "";
      $("#netease-qrcode-image").attr("src", "").addClass("qrcode-image-hidden");
      $("#netease-qrcode-link-wrap").hide();
      $("#netease-qrcode-link").attr("href", "#").text("");
      $status.text("已退出网易云登录");
      loadNeteaseAccount();
    })
    .fail(function () {
      $status.text("退出网易云登录失败");
    });
}

function loadNeteaseConfig() {
  const $quality = $("#netease-quality");
  const $identity = $("#netease-identity");
  if (!$quality.length || !$identity.length) return;
  $.ajax({
    url: "/api/netease/config",
    type: "GET",
    timeout: 8000,
    cache: false,
  }).done(function (data) {
    if (!data || !data.success) return;
    if (data.quality) $quality.val(data.quality);
    if (data.identity) $identity.val(data.identity);
  });
}

function saveNeteaseConfig() {
  const $status = $("#netease-config-status");
  const $btn = $("#save-netease-config");
  const payload = {
    quality: $("#netease-quality").val(),
    identity: $("#netease-identity").val(),
  };
  $btn.prop("disabled", true);
  $status.text("正在保存...");
  $.ajax({
    url: "/api/netease/config",
    type: "POST",
    contentType: "application/json",
    data: JSON.stringify(payload),
    timeout: 10000,
  })
    .done(function (data) {
      if (data && data.success) {
        $status.text(
          "已保存：音质 " + data.quality + "，客户端身份 " + data.identity
        );
      } else {
        $status.text((data && data.error) || "保存网易云设置失败");
      }
    })
    .fail(function () {
      $status.text("保存网易云设置失败");
    })
    .always(function () {
      $btn.prop("disabled", false);
    });
}

function loginNeteaseCookie() {
  const cookie = ($("#netease-cookie-input").val() || "").trim();
  const $status = $("#netease-qrcode-status");
  const $btn = $("#netease-cookie-login");
  if (!cookie) {
    $status.text("请先粘贴网易云 Cookie");
    return;
  }
  $btn.prop("disabled", true);
  $status.text("正在验证网易云 Cookie...");
  $.ajax({
    url: "/api/netease/login/cookie",
    type: "POST",
    contentType: "application/json",
    data: JSON.stringify({ cookie: cookie }),
    timeout: 15000,
  })
    .done(function (data) {
      if (data && data.success) {
        const name = data.account && data.account.nickname ? "：" + escapeHtml(data.account.nickname) : "";
        $status.text("网易云 Cookie 登录成功" + name);
        $("#netease-cookie-input").val("");
        loadNeteaseAccount();
      } else {
        $status.text((data && data.message) || "网易云 Cookie 登录失败");
      }
    })
    .fail(function () {
      $status.text("网易云 Cookie 登录请求失败");
    })
    .always(function () {
      $btn.prop("disabled", false);
    });
}

function loadNeteaseRights() {
  const $status = $("#netease-rights-status");
  const $btn = $("#load-netease-rights");
  $btn.prop("disabled", true);
  $status.text("正在查询免费听权益...");
  $.ajax({
    url: "/api/netease/rights",
    type: "GET",
    timeout: 12000,
    cache: false,
  })
    .done(function (data) {
      if (data && data.success) {
        const totalSec = Math.max(0, Math.floor((Number(data.remaining_ms) || 0) / 1000));
        const mins = Math.floor(totalSec / 60);
        const secs = totalSec % 60;
        const title = data.title ? "（" + escapeHtml(data.title) + "）" : "";
        $status.text("免费听剩余：" + mins + " 分 " + secs + " 秒" + title);
      } else {
        $status.text((data && data.error) || "查询免费听权益失败");
      }
    })
    .fail(function () {
      $status.text("查询免费听权益失败");
    })
    .always(function () {
      $btn.prop("disabled", false);
    });
}

// ============ 字体加载检测 ============
// 检测字体加载完成，避免图标文字闪烁
(function () {
  // 使用 Promise.race 实现超时保护
  const fontLoadTimeout = new Promise(resolve => {
    setTimeout(() => {
      console.warn('字体加载超时，强制显示图标');
      resolve('timeout');
    }, 3000);
  });

  const fontLoadReady = document.fonts.ready.then(() => 'loaded');

  Promise.race([fontLoadReady, fontLoadTimeout]).then((result) => {
    document.body.classList.add('fonts-loaded');
    if (result === 'loaded') {
      console.log('Material Icons 字体加载完成');
    }
  }).catch((error) => {
    console.error('字体加载检测失败:', error);
    // 出错时也显示图标，避免永久隐藏
    document.body.classList.add('fonts-loaded');
  });
})();

$(function () {
  $("#refresh-qrcode").on("click", fetchQRCode);
  $("#refresh-netease-qrcode").on("click", fetchNeteaseQRCode);
  $("#copy-netease-qrcode-link").on("click", function () {
    const $btn = $(this);
    const text = neteaseQrUrl || $("#netease-qrcode-link").attr("href") || "";
    if (!text || text === "#") return;
    const done = function () {
      $btn.text("已复制授权链接");
      setTimeout(function () { $btn.text("复制授权链接"); }, 1500);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done).catch(function () {
        window.prompt("请复制授权链接：", text);
      });
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); done(); } catch (e) { window.prompt("请复制授权链接：", text); }
      document.body.removeChild(ta);
    }
  });
  $("#netease-logout").on("click", logoutNetease);
  $("#save-netease-config").on("click", saveNeteaseConfig);
  $("#netease-cookie-login").on("click", loginNeteaseCookie);
  $("#load-netease-rights").on("click", loadNeteaseRights);
  $("#refresh-netease-account-top").on("click", function () {
    loadTopNeteaseAccount(true);
  });
  $("#voice-log-refresh").on("click", function () {
    loadVoiceLogs(true);
  });
  $("#voice-log-pause").on("click", function () {
    voiceLogPaused = !voiceLogPaused;
    $(this).text(voiceLogPaused ? "继续自动刷新" : "暂停自动刷新");
    if (!voiceLogPaused) loadVoiceLogs(false);
  });
  loadVoiceLogs(true);
  startVoiceLogTimer();
  loadNeteaseAccount();
  loadNeteaseConfig();
  loadTopNeteaseAccount(false);

  // 拉取版本
  $.get("/getversion", function (data, status) {
    console.log(data, status, data["version"]);
    $("#version").text(`${data.version}`);
  });

  // 遍历所有的select元素，默认选中只有1个选项的
  const autoSelectOne = () => {
    $("select").each(function () {
      // 如果select元素仅有一个option子元素
      if ($(this).children("option").length === 1) {
        // 选中这个option
        $(this).find("option").prop("selected", true);
      }
    });
  };

  function updateCheckbox(selector, mi_did, device_list, accountPassValid) {
    // 清除现有的内容
    $(selector).empty();

    // 将 mi_did 字符串通过逗号分割转换为数组，以便于判断默认选中项
    var selected_dids = mi_did.split(",");

    //如果device_list为空，则可能是未设置小米账号密码或者已设置密码，但是没有过小米验证，此处需要提示用户
    if (device_list.length == 0) {
      const loginTips = accountPassValid
        ? `<div class="login-tips">未发现可用的小爱设备，请检查账号密码是否输错，并关闭加速代理或在<a href="https://www.mi.com">小米官网</a>登陆过人脸或滑块验证。如仍未解决。请根据<a href="https://github.com/hanxi/xiaomusic/issues/99">FAQ</a>的内容解决问题。</div>`
        : `<div class="login-tips">未发现可用的小爱设备，请先在下面的输入框中设置小米的<b>账号、密码或者cookie</b></div>`;
      $(selector).append(loginTips);
      return;
    }
    $.each(device_list, function (index, device) {
      var did = device.miotDID;
      var hardware = device.hardware;
      var name = device.name;
      // 创建复选框元素
      var checkbox = $("<input>", {
        type: "checkbox",
        id: did,
        value: `${did}`,
        class: "custom-checkbox", // 添加样式类
        // 如果mi_did中包含了该did，则默认选中
        checked: selected_dids.indexOf(did) !== -1,
      });

      // 创建标签元素
      var label = $("<label>", {
        for: did,
        class: "checkbox-label", // 添加样式类
        text: `【${hardware} ${did}】${name}`, // 设定标签内容
      });

      // 将复选框和标签添加到目标选择器元素中
      $(selector).append(checkbox).append(label);
    });
  }

  function getSelectedDids(containerSelector) {
    var selectedDids = [];

    // 仅选择给定容器中选中的复选框
    $(containerSelector + " .custom-checkbox:checked").each(function () {
      var did = this.value;
      selectedDids.push(did);
    });

    return selectedDids.join(",");
  }

  // 获取设备列表（供“获取设备列表”按钮和初始加载共用）
  function fetchDeviceList(callback) {
    $.get("/getsetting?need_device_list=true", function (data, status) {
      if (typeof callback === "function") {
        callback(data, status);
      }
    }).fail(function (xhr) {
      alert(
        "获取设备列表失败: " +
          (xhr.responseJSON && xhr.responseJSON.detail
            ? xhr.responseJSON.detail
            : xhr.statusText)
      );
    });
  }

  // 初始加载：拉取配置并填充表单与设备列表
  fetchDeviceList(function (data, status) {
    console.log(data, status);
    var accountPassValid = data.account && data.password;
    updateCheckbox("#mi_did", data.mi_did || "", data.device_list || [], accountPassValid);

    for (const key in data) {
      const $element = $("#" + key);
      if ($element.length) {
        if (data[key] === true) {
          $element.val("true");
        } else if (data[key] === false) {
          $element.val("false");
        } else {
          $element.val(data[key]);
        }
      }
    }

    autoSelectOne();
    if (typeof toggleMultiResultAction === "function") {
      toggleMultiResultAction();
    }
    if (typeof toggleCoverSelect === "function") {
      toggleCoverSelect();
    }
    var $audioIdSel = $("#use_music_audio_id");
    if (!$audioIdSel.val()) {
      $audioIdSel.prop("selectedIndex", 0);
    }
    $audioIdSel.trigger("change");
  });

    $("#update-devices").on("click", function () {
    var $btn = $(this);
    var oldText = $btn.text();
    $btn.prop("disabled", true).text("更新中…");
    $.get("/device_list")
      .done(function (data) {
        var currentMiDid = getSelectedDids("#mi_did");
        var raw = data.devices || {};
        var deviceList = Object.keys(raw).map(function (did) {
          var d = raw[did];
          return { miotDID: d.did || did, hardware: d.hardware || "", name: d.name || "" };
        });
        updateCheckbox("#mi_did", currentMiDid, deviceList);
      })
      .fail(function (xhr) {
        alert("更新设备列表失败: " + (xhr.responseJSON && xhr.responseJSON.detail ? xhr.responseJSON.detail : xhr.statusText));
      })
      .always(function () {
        $btn.prop("disabled", false).text(oldText);
      });
  });


  $(".save-button").on("click", () => {
    var setting = $("#setting");
    var inputs = setting.find("input, select, textarea");
    var data = {};
    inputs.each(function () {
      var id = this.id;
      if (id) {
        data[id] = $(this).val();
      }
    });
    var did_list = getSelectedDids("#mi_did");
    data["mi_did"] = did_list;
    console.log(data);

    $.ajax({
      type: "POST",
      url: "/savesetting",
      contentType: "application/json",
      data: JSON.stringify(data),
      success: (msg) => {
        alert(msg);
        location.reload();
      },
      error: (msg) => {
        alert(msg);
      },
    });
  });

  $("#get_music_list").on("click", () => {
    var music_list_url = $("#music_list_url").val();
    console.log("music_list_url", music_list_url);
    var data = {
      url: music_list_url,
    };
    $.ajax({
      type: "POST",
      url: "/downloadjson",
      contentType: "application/json",
      data: JSON.stringify(data),
      success: (res) => {
        if (res.ret == "OK") {
          $("#music_list_json").val(res.content);
        } else {
          console.log(res);
          alert(res.ret);
        }
      },
      error: (res) => {
        console.log(res);
        alert(res);
      },
    });
  });

  $("#refresh_music_tag").on("click", () => {
    $.ajax({
      type: "POST",
      url: "/refreshmusictag",
      contentType: "application/json",
      success: (res) => {
        console.log(res);
        alert(res.ret);
      },
      error: (res) => {
        console.log(res);
        alert(res);
      },
    });
  });

  $("#upload_yt_dlp_cookie").on("click", () => {
    var fileInput = document.getElementById("yt_dlp_cookies_file");
    var file = fileInput.files[0]; // 获取文件对象
    if (file) {
      var formData = new FormData();
      formData.append("file", file);
      $.ajax({
        url: "/uploadytdlpcookie",
        type: "POST",
        data: formData,
        processData: false,
        contentType: false,
        success: function (res) {
          console.log(res);
          alert("上传成功");
        },
        error: function (jqXHR, textStatus, errorThrown) {
          console.log(res);
          alert("上传失败");
        },
      });
    } else {
      alert("请选择一个文件");
    }
  });

  $("#clear_cache").on("click", () => {
    localStorage.clear();
    alert("清除成功");
  });

  $("#cleantempdir").on("click", () => {
    $.ajax({
      type: "POST",
      url: "/api/file/cleantempdir",
      contentType: "application/json",
      data: JSON.stringify({}),
      success: (msg) => {
        alert(msg.ret);
      },
      error: (msg) => {
        alert(msg);
      },
    });
  });

  $("#hostname").on("change", function () {
    const hostname = $(this).val();
    // 检查是否包含端口号（1到5位数字）
    if (hostname.match(/:\d{1,5}$/)) {
      alert("hostname禁止带端口号");
      // 移除端口号
      $(this).val(hostname.replace(/:\d{1,5}$/, ""));
    }
  });

  $("#auto-hostname").on("click", () => {
    const protocol = window.location.protocol;
    const hostname = window.location.hostname;
    if (hostname == "127.0.0.1" || hostname == "localhost") {
      alert("hostname 不能是 127.0.0.1 或者 localhost");
    }
    const baseUrl = `${protocol}//${hostname}`;
    console.log(baseUrl);
    $("#hostname").val(baseUrl);
  });

  $("#auto-port").on("click", () => {
    let port = window.location.port;
    if (port == 0) {
      const protocol = window.location.protocol;
      if (protocol == "https:") {
        port = 443;
      } else {
        port = 80;
      }
    }
    console.log(port);
    $("#public_port").val(port);
  });

  // 高级配置折叠功能
  const toggleBtn = $("#advancedConfigToggle");
  const content = $("#advancedConfigContent");

  // 从localStorage读取折叠状态，默认折叠
  const isCollapsed =
    localStorage.getItem("advancedConfigCollapsed") !== "false";

  // 初始化状态
  if (isCollapsed) {
    toggleBtn.addClass("collapsed");
    content.addClass("collapsed");
  }

  // 点击切换折叠状态
  toggleBtn.on("click", function () {
    const willCollapse = !toggleBtn.hasClass("collapsed");

    if (willCollapse) {
      toggleBtn.addClass("collapsed");
      content.addClass("collapsed");
      localStorage.setItem("advancedConfigCollapsed", "true");
    } else {
      toggleBtn.removeClass("collapsed");
      content.removeClass("collapsed");
      localStorage.setItem("advancedConfigCollapsed", "false");
    }
  });

  // Tab 切换功能
  $(".auth-tab-button").on("click", function () {
    const tabName = $(this).data("tab");

    // 移除所有 active 类
    $(".auth-tab-button").removeClass("active");
    $(".auth-tab-content").removeClass("active");

    // 添加当前 active 类
    $(this).addClass("active");
    $("#tab-" + tabName).addClass("active");

    if (tabName === "netease-qrcode") {
      loadNeteaseAccount();
      loadNeteaseConfig();
    }
  });

  // 支持从网易云页面“登录设置”直接跳到网易云扫码 tab
  if (location.hash === "#netease" || new URLSearchParams(location.search).get("tab") === "netease") {
    $('.auth-tab-button[data-tab="netease-qrcode"]').trigger("click");
  }

  // 高级配置 Tab 切换：委托到高级配置容器，阻止冒泡并强制切换面板
  $("#advancedConfigContent").on("click", ".config-tab-button", function (e) {
    e.preventDefault();
    e.stopPropagation();

    var $btn = $(this);
    var panelId = $btn.attr("aria-controls") || ("tab-" + $btn.data("tab"));
    if (!panelId) return;

    $("#advancedConfigContent .config-tab-button").removeClass("active").attr("aria-selected", "false");
    $btn.addClass("active").attr("aria-selected", "true");

    $("#advancedConfigContent .config-tab-content").removeClass("active");
    var $panel = $("#" + panelId);
    if ($panel.length) {
      $panel.addClass("active");
    }
  });

  // 功能操作区域折叠功能
  const operationToggle = $("#operationToggle");
  const operationContent = $("#operationContent");

  // 从localStorage读取折叠状态，默认折叠
  const operationCollapsedState = localStorage.getItem("operationCollapsed");
  const isOperationCollapsed =
    operationCollapsedState === null || operationCollapsedState === "true";

  // 初始化状态
  if (!isOperationCollapsed) {
    // 如果用户之前展开过，则移除 collapsed 类
    operationToggle.removeClass("collapsed");
    operationContent.removeClass("collapsed");
  }

  // 点击切换折叠状态
  operationToggle.on("click", function () {
    const willCollapse = !operationToggle.hasClass("collapsed");

    if (willCollapse) {
      operationToggle.addClass("collapsed");
      operationContent.addClass("collapsed");
      localStorage.setItem("operationCollapsed", "true");
    } else {
      operationToggle.removeClass("collapsed");
      operationContent.removeClass("collapsed");
      localStorage.setItem("operationCollapsed", "false");
    }
  });

  // 工具链接区域折叠功能
  const toolsToggle = $("#toolsToggle");
  const toolsContent = $("#toolsContent");

  // 从localStorage读取折叠状态，默认折叠
  const toolsCollapsedState = localStorage.getItem("toolsCollapsed");
  const isToolsCollapsed =
    toolsCollapsedState === null || toolsCollapsedState === "true";

  // 初始化状态
  if (!isToolsCollapsed) {
    // 如果用户之前展开过，则移除 collapsed 类
    toolsToggle.removeClass("collapsed");
    toolsContent.removeClass("collapsed");
  }

  // 点击切换折叠状态
  toolsToggle.on("click", function () {
    const willCollapse = !toolsToggle.hasClass("collapsed");

    if (willCollapse) {
      toolsToggle.addClass("collapsed");
      toolsContent.addClass("collapsed");
      localStorage.setItem("toolsCollapsed", "true");
    } else {
      toolsToggle.removeClass("collapsed");
      toolsContent.removeClass("collapsed");
      localStorage.setItem("toolsCollapsed", "false");
    }
  });

  // ============ 无障碍功能 ============

  // Tab 切换功能增强
  const tabButtons = $(".auth-tab-button");
  const tabPanels = $(".auth-tab-content");

  // Tab 切换函数
  function switchTab(index) {
    // 更新按钮状态
    tabButtons.removeClass("active").attr("aria-selected", "false");
    $(tabButtons[index]).addClass("active").attr("aria-selected", "true");

    // 更新面板显示
    tabPanels.removeClass("active");
    $(tabPanels[index]).addClass("active");

    // 移动焦点到激活的 Tab
    tabButtons[index].focus();
  }

  // Tab 按钮点击事件
  tabButtons.on("click", function () {
    const index = tabButtons.index(this);
    switchTab(index);
  });

  // Tab 键盘导航
  tabButtons.on("keydown", function (e) {
    const currentIndex = tabButtons.index(this);
    let newIndex = currentIndex;

    switch (e.key) {
      case "ArrowLeft":
        // 左箭头 - 前一个 Tab
        newIndex = currentIndex > 0 ? currentIndex - 1 : tabButtons.length - 1;
        e.preventDefault();
        break;
      case "ArrowRight":
        // 右箭头 - 下一个 Tab
        newIndex = currentIndex < tabButtons.length - 1 ? currentIndex + 1 : 0;
        e.preventDefault();
        break;
      case "Home":
        // Home 键 - 第一个 Tab
        newIndex = 0;
        e.preventDefault();
        break;
      case "End":
        // End 键 - 最后一个 Tab
        newIndex = tabButtons.length - 1;
        e.preventDefault();
        break;
      default:
        return;
    }

    if (newIndex !== currentIndex) {
      switchTab(newIndex);
    }
  });

  // 高级配置折叠按钮的 ARIA 更新
  function updateAdvancedConfigAria() {
    const isExpanded = !toggleBtn.hasClass("collapsed");
    toggleBtn.attr("aria-expanded", isExpanded ? "true" : "false");
  }

  // 初始化 ARIA 状态
  updateAdvancedConfigAria();

  // 修改高级配置折叠点击事件，添加 ARIA 更新
  toggleBtn.off("click").on("click", function () {
    const willCollapse = !toggleBtn.hasClass("collapsed");

    if (willCollapse) {
      toggleBtn.addClass("collapsed");
      content.addClass("collapsed");
      localStorage.setItem("advancedCollapsed", "true");
    } else {
      toggleBtn.removeClass("collapsed");
      content.removeClass("collapsed");
      localStorage.setItem("advancedCollapsed", "false");
    }

    // 更新 ARIA 属性
    updateAdvancedConfigAria();
  });

  // 高级配置折叠按钮的键盘支持
  toggleBtn.on("keydown", function (e) {
    if (e.key === "Enter" || e.key === " ") {
      $(this).click();
      e.preventDefault();
    }
  });

  // 工具折叠按钮的 ARIA 更新
  function updateToolsAria() {
    const isExpanded = !toolsToggle.hasClass("collapsed");
    toolsToggle.attr("aria-expanded", isExpanded ? "true" : "false");
  }

  // 初始化工具折叠的 ARIA 状态
  if (typeof toolsToggle !== "undefined" && toolsToggle.length > 0) {
    updateToolsAria();

    // 修改工具折叠点击事件，添加 ARIA 更新
    toolsToggle.off("click").on("click", function () {
      const willCollapse = !toolsToggle.hasClass("collapsed");

      if (willCollapse) {
        toolsToggle.addClass("collapsed");
        toolsContent.addClass("collapsed");
        localStorage.setItem("toolsCollapsed", "true");
      } else {
        toolsToggle.removeClass("collapsed");
        toolsContent.removeClass("collapsed");
        localStorage.setItem("toolsCollapsed", "false");
      }

      // 更新 ARIA 属性
      updateToolsAria();
    });

    // 工具折叠按钮的键盘支持
    toolsToggle.on("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        $(this).click();
        e.preventDefault();
      }
    });
  }

  // 为所有自定义按钮添加键盘支持
  $('[role="button"]').on("keydown", function (e) {
    if (e.key === "Enter" || e.key === " ") {
      $(this).click();
      e.preventDefault();
    }
  });

  window.toggleMultiResultAction = function () {
    var val = $("#enable_multi_result_selection").val();
    if (val === "false") {
      $("#multi_result_action_row").show();
    } else {
      $("#multi_result_action_row").hide();
    }
  };

  // 联动启用封面和封面选择
  window.toggleCoverSelect = function () {
    var isContinuePlay = $("#continue_play").val() === "true";
    var $coverSelect = $("#use_music_audio_id");
    var $coverLabel = $('label[for="use_music_audio_id"]');
    var $coverPreview = $("#cover_preview");
    if (isContinuePlay) {
      $coverSelect.prop("disabled", false);
      $coverLabel.css("color", "");
      $coverSelect.css("color", "");

      // 恢复正常状态
      $coverPreview.css("opacity", "1");
      $coverSelect.trigger("change");
    } else {
      $coverSelect.prop("disabled", true);
      $coverLabel.css("color", "#999");
      $coverSelect.css("color", "transparent");

      // 变成默认占位图
      $coverPreview.attr("src", "https://y.gtimg.cn/music/photo_new/T001R500x500M000000s13WK28L1rN.jpg");
      $coverPreview.css("display", "block");
      $coverPreview.css("opacity", "0.4");
    }
  };

  $("#continue_play").on("change", window.toggleCoverSelect);

  // 封面下拉框的图片切换逻辑
  $("#use_music_audio_id").on("change", function() {
    // 只有在 continue_play 为 true（开启状态）时，才允许切换图片
    if ($("#continue_play").val() === "true") {
      var imgSrc = $(this).find("option:selected").attr("data-img");
      var $preview = $("#cover_preview");
      if (imgSrc) {
        $preview.attr("src", imgSrc).css("display", "block");
      } else {
        $preview.css("display", "none");
      }
    }
  });

  $("#use_music_audio_id").trigger("change");

});
