import { expect, test } from "vitest";
import { toCents } from "./money";

test.each([
  ["129.90", 12990],
  ["129.9", 12990],
  ["19.99", 1999],
  ["5", 500],
])("parses %s", (input, cents) => expect(toCents(input)).toBe(cents));

test.each(["", "0", "-5", "1.999", "abc", "1,50"])("rejects %j", (input) =>
  expect(toCents(input)).toBeNull(),
);
