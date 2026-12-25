// The Crew Room keeps the sign-in in sessionStorage, which ends when the app is closed.
// The app keeps a copy with its own data for this address, so a person does not sign in at every
// start. Signing out removes both, and the sign-in still ends when the Crew Room says so.
(() => {
  const keys = ["crew.access", "crew.refresh", "crew.email"];
  const copy = (key) => `crewroom.app.${key}`;
  try {
    const { setItem, removeItem } = Storage.prototype;
    if (!keys.some((key) => sessionStorage.getItem(key))) {
      for (const key of keys) {
        const kept = localStorage.getItem(copy(key));
        if (kept) sessionStorage.setItem(key, kept);
      }
    }
    Storage.prototype.setItem = function (key, value) {
      setItem.call(this, key, value);
      if (this === sessionStorage && keys.includes(key)) setItem.call(localStorage, copy(key), value);
    };
    Storage.prototype.removeItem = function (key) {
      removeItem.call(this, key);
      if (this === sessionStorage && keys.includes(key)) removeItem.call(localStorage, copy(key));
    };
  } catch { /* no storage on this page */ }
})();
