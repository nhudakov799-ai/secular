const TRACKING_URL = 'https://secular.online/tracking/';
const ORDER_CODE = /^[A-Za-z0-9]{15}$/;
const SHEET_ID = 0;
const DATE_COLUMN = 8;
const DATE_HEADER = 'Добавлено в таблицу';

function setupSecularSync() {
  const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = spreadsheet.getSheets().find(item => item.getSheetId() === SHEET_ID);
  if (!sheet || sheet.getRange('A1').getDisplayValue().trim() !== 'Код клиента') {
    throw new Error('Не найден ожидаемый столбец «Код клиента» в A1.');
  }
  const dateHeader = sheet.getRange(1, DATE_COLUMN);
  if (dateHeader.getValue() !== DATE_HEADER) {
    const occupied = sheet.getRange(1, DATE_COLUMN, Math.max(1, sheet.getLastRow()), 1);
    if (!occupied.isBlank()) throw new Error('Столбец H уже занят.');
    dateHeader.setValue(DATE_HEADER);
  }
  const settings = PropertiesService.getScriptProperties();
  if ((settings.getProperty('SECULAR_SYNC_TOKEN') || '').length < 32) {
    throw new Error('Добавьте ключ SECULAR_SYNC_TOKEN в свойства скрипта.');
  }
  settings.setProperty('SECULAR_SHEET', spreadsheet.getId());
  const triggers = ScriptApp.getProjectTriggers();
  if (!triggers.some(trigger => trigger.getHandlerFunction() === 'recordSecularEdit')) {
    ScriptApp.newTrigger('recordSecularEdit').forSpreadsheet(spreadsheet).onEdit().create();
  }
  if (!triggers.some(trigger => trigger.getHandlerFunction() === 'syncSecularOrders')) {
    ScriptApp.newTrigger('syncSecularOrders').timeBased().everyHours(1).create();
  }
  syncSecularOrders();
}

function recordSecularEdit(event) {
  const range = event.range;
  const sheet = range.getSheet();
  if (sheet.getSheetId() !== SHEET_ID || range.getColumn() !== 1 || range.getLastRow() < 2) return;

  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  let orders;
  try {
    const first = Math.max(2, range.getRow());
    const count = range.getLastRow() - first + 1;
    const codes = sheet.getRange(first, 1, count, 1).getDisplayValues();
    const dates = sheet.getRange(first, DATE_COLUMN, count, 1);
    const dateValues = dates.getValues();
    const now = new Date();
    orders = [];
    codes.forEach(([value], index) => {
      const code = value.trim();
      if (!ORDER_CODE.test(code)) return;
      if (!dateValues[index][0] && !event.oldValue) dateValues[index][0] = now;
      orders.push([code, dateValues[index][0]]);
    });
    dates.setValues(dateValues);
    SpreadsheetApp.flush();
  } finally {
    lock.releaseLock();
  }
  sendSecularOrders(orders);
}

function syncSecularOrders() {
  const spreadsheet = SpreadsheetApp.openById(
    PropertiesService.getScriptProperties().getProperty('SECULAR_SHEET')
  );
  const sheet = spreadsheet.getSheets().find(item => item.getSheetId() === SHEET_ID);
  const count = sheet.getLastRow() - 1;
  if (count <= 0) return;

  const codes = sheet.getRange(2, 1, count, 1).getDisplayValues();
  const dates = sheet.getRange(2, DATE_COLUMN, count, 1).getValues();
  const orders = new Map();
  codes.forEach(([value], index) => {
    const code = value.trim();
    if (!ORDER_CODE.test(code)) return;
    const date = dates[index][0];
    if (!orders.has(code) || date instanceof Date) orders.set(code, date);
  });
  sendSecularOrders([...orders]);
}

function sendSecularOrders(orders) {
  const secret = PropertiesService.getScriptProperties().getProperty('SECULAR_SYNC_TOKEN');
  for (let i = 0; i < orders.length; i += 20) {
    const responses = UrlFetchApp.fetchAll(orders.slice(i, i + 20).map(([code, date]) => ({
      url: TRACKING_URL,
      method: 'post',
      contentType: 'application/json',
      headers: { Authorization: 'Bearer ' + secret },
      payload: JSON.stringify({ code, addedAt: date instanceof Date ? date.toISOString() : '' }),
      followRedirects: false,
      muteHttpExceptions: true,
    })));
    if (responses.some(response => response.getResponseCode() !== 204)) {
      throw new Error('Сайт не принял часть кодов. Следующая синхронизация повторит отправку.');
    }
  }
}
