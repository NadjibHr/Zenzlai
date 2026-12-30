/* Code in answers: its words sorted into kinds, so that chat.css can colour them. Unknown languages stay plain. */
(function () {
  "use strict";
  const LA = window.LA, h = LA.h;
  const words = (s) => new Set(s.split(" "));
  const LONGEST = 50000;                                            // longer code stays plain: colouring it would hold up the page
  // every pattern stops at the first character that does not fit, so a file with a quote or comment that never ends costs no more than its length
  const STRING = "\"(?:\\\\.|[^\"\\\\\\n])*\"?|'(?:\\\\.|[^'\\\\\\n])*'?";
  const NUMBER = "\\b0[xXbB][\\da-fA-F_']+\\w*|\\b\\d[\\d._']*(?:[eE][+-]?\\d+)?\\w*";
  const WORD = "[A-Za-z_$][\\w$]*";
  const make = (parts) => new RegExp(["comment", "string", "extra", "number", "word"].filter((k) => parts[k]).map((k) => `(?<${k}>${parts[k]})`).join("|"), "gm");
  const SLASHES = "\\/\\/[^\\n]*|\\/\\*[^*]*(?:\\*(?!\\/)[^*]*)*(?:\\*\\/)?";
  const C = {
    find: make({ comment: SLASHES, string: STRING, extra: "^[ \\t]*#[ \\t]*\\w+", number: NUMBER, word: WORD }), extra: "k",
    keys: words("if else for while do switch case default break continue return goto sizeof typedef struct union enum static extern const volatile inline register class public private protected virtual override final template typename namespace using new delete this try catch throw operator friend explicit constexpr noexcept nullptr true false NULL auto"),
    types: words("void int char short long float double signed unsigned bool size_t ssize_t int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t uintptr_t intptr_t byte word String string vector map wchar_t"),
  };
  const PYTHON = {
    find: make({ comment: "#[^\\n]*", string: "[rRbBuUfF]{0,2}(?:\"\"\"[^\"]*(?:\"(?!\"\")[^\"]*)*(?:\"\"\")?|'''[^']*(?:'(?!'')[^']*)*(?:''')?|" + STRING + ")", extra: "^[ \\t]*@[\\w.]+", number: NUMBER, word: WORD }), extra: "f",
    keys: words("and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try while with yield True False None self"),
    types: words("int float str bool bytes bytearray list dict set tuple object type complex frozenset"),
  };
  const JAVASCRIPT = {
    find: make({ comment: SLASHES, string: "`(?:\\\\[^]|[^`\\\\])*`?|" + STRING, number: NUMBER, word: WORD }),
    keys: words("async await break case catch class const continue debugger default delete do else export extends finally for from function if import in instanceof let new of return static super switch this throw try typeof var void while with yield true false null undefined interface type enum implements public private readonly as"),
    types: words("string number boolean any unknown never object Array Object Map Set Promise String Number Boolean Date Error JSON Math RegExp Symbol"),
  };
  const JSON_ = { find: make({ string: STRING, number: "-?(?:" + NUMBER + ")", word: WORD }), keys: words("true false null"), types: words(""), names: true };
  const SHELL = {
    find: make({ comment: "(?:^|[ \\t])#[^\\n]*", string: "\"(?:\\\\[^]|[^\"\\\\])*\"?|'[^']*'?", extra: "\\$\\{[^}\\n]*\\}?|\\$[\\w@#?!*-]+", number: "\\b\\d+\\b", word: "[A-Za-z_][\\w-]*" }), extra: "t",
    keys: words("if then else elif fi for in do done while until case esac function return exit export local readonly set unset source alias echo cd sudo"), types: words(""),
  };
  const LANGUAGES = [
    ["C", C, "c h"], ["C++", C, "cpp c++ cc cxx hpp"], ["Arduino", C, "ino arduino"], ["Python", PYTHON, "python py python3"], ["JavaScript", JAVASCRIPT, "javascript js jsx mjs"],
    ["TypeScript", JAVASCRIPT, "typescript ts tsx"], ["JSON", JSON_, "json jsonc"], ["Shell", SHELL, "shell sh bash zsh"],
  ];
  const known = new Map(LANGUAGES.flatMap(([name, rules, tags]) => tags.split(" ").map((t) => [t, { name, rules }])));
  const lookup = (tag) => known.get(tag.toLowerCase());

  /* the word after ``` and the code itself, as nodes. Always text, never markup. */
  LA.codeName = (tag) => (lookup(tag) || {}).name || tag.slice(0, 24) || "Code";
  LA.code = function (text, tag) {
    const rules = (lookup(tag) || {}).rules;
    if (!rules || text.length > LONGEST) return [text];
    const out = [];
    let at = 0;
    for (const m of text.matchAll(rules.find)) {
      const g = m.groups, end = m.index + m[0].length;
      let kind = g.comment ? "c" : g.string ? "n" : g.extra ? rules.extra : g.number ? "n" : null;
      if (g.word) kind = rules.keys.has(g.word) ? "k" : rules.types.has(g.word) ? "t" : text[end] === "(" ? "f" : null;
      if (g.string && rules.names && /^\s{0,8}:/.test(text.slice(end, end + 9))) kind = "t";      // the name of a value in JSON
      if (!kind) continue;
      if (m.index > at) out.push(text.slice(at, m.index));
      out.push(h("span", { class: kind, text: m[0] }));
      at = end;
    }
    if (at < text.length) out.push(text.slice(at));
    return out;
  };
})();
