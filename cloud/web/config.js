// Supabase project of the web dashboard. The publishable key is meant for web pages: the database
// only answers a signed-in, listed email (row level security in cloud/supabase/schema.sql).
window.PIVOT_CLOUD = {
  url: "https://gczjnyttdipbvburocbm.supabase.co",
  key: "sb_publishable_hZIhleqxReusgLtnaLdhyQ_BF1byci_",
  offlineAfterS: 90,      // no data from the engine for this long: the page says the engine is offline
  pollS: 1,               // how often the page reads new data (seconds)
};
