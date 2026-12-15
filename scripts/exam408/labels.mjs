import { FileBlob, SpreadsheetFile } from "@oai/artifact-tool";
import fs from "node:fs/promises";

const [source, input, target, preview] = process.argv.slice(2);
const book = await SpreadsheetFile.importXlsx(await FileBlob.load(source));
const sheet = book.worksheets.getItem("Sheet1");
const render = async (range, file) => {
  const img = await book.render({sheetName: "Sheet1", range, scale: 1.25, format: "png"});
  await fs.writeFile(file, new Uint8Array(await img.arrayBuffer()));
};
if (input === "--check") {
  await render("W1:AA5", target);
  await render("W1619:AA1625", preview);
} else {
  await render("W1:Z4", preview);
  const edits = JSON.parse(await fs.readFile(input, "utf8"));
  for (const {row, purpose, subject} of edits) {
    sheet.getRange(`Z${row}:AA${row}`).values = [[purpose, subject || null]];
  }
  sheet.getRange("AA1").values = [["考研科目"]];
  sheet.getRange("AA1:AA6622").format.columnWidth = 29;
  const exportBook = await SpreadsheetFile.exportXlsx(book);
  await exportBook.save(target);
}
