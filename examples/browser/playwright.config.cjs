module.exports = {
  testDir: './checks',
  reporter: 'json',
  workers: 1,
  retries: 0,
  timeout: 12000,
  expect: { timeout: 1500 },
  use: {
    viewport: { width: 160, height: 120 },
    deviceScaleFactor: 1,
    headless: true,
  },
};
