// Which device and browser this is, from what the browser says about itself. No page and no
// imports, so the tests run it as it is (tests/test_crew_web.py).

// touch: how many fingers the screen takes. coarse: a finger is the main pointer.
export function deviceOf({ ua, touch = 0, coarse = false }) {
  if (/iPhone|iPod/.test(ua)) return "iphone";
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && touch > 1 && coarse)) return "ipad"; // an iPad says it is a Mac; on a Mac with a touch screen the main pointer is not a finger
  if (/Android/.test(ua)) return "android";
  if (/CrOS/.test(ua)) return "chromebook";
  if (/Windows/.test(ua)) return "windows";
  if (/Macintosh/.test(ua)) return "mac";
  return coarse ? "android" : "linux"; // an Android phone that asks for the desktop site says it is Linux
}

export function browserOf(ua) {
  if (/Edg(e|A|iOS)?\//.test(ua)) return "edge";
  if (/Firefox\/|FxiOS\//.test(ua)) return "firefox";
  if (/SamsungBrowser\/|OPR\/|OPT\/|OPiOS\/|DuckDuckGo\/|Vivaldi\//.test(ua)) return "other";
  if (/Chrome\/|CriOS\//.test(ua)) return "chrome";
  return /Safari\//.test(ua) ? "safari" : "other";
}

// The desktop app adds its name to what its browser part says.
export const desktopApp = (ua) => /\bCrewRoomApp\//.test(ua);

export const megabytes = (bytes) => `${Math.max(1, Math.round(bytes / 1e6))} MB`;
