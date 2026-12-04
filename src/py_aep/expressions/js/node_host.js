// Runs the prelude in Node and answers Python over stdin/stdout, one JSON
// message per line. Host calls block on stdin, so they stay synchronous for
// the expression. Python may send a nested eval while this side waits for a
// reply.
'use strict';
var fs = require('fs');
var vm = require('vm');
var StringDecoder = require('string_decoder').StringDecoder;
var exit = process.exit.bind(process);
var BufferRef = Buffer;

var decoder = new StringDecoder('utf8');
var pending = '';
var buf = BufferRef.alloc(65536);

// Leaves the expression realm with AE's globals and our `__` names only, and
// removes the built-ins AE's V8 does not have yet.
function restrict(names, keep, mask) {
  var allowed = {};
  for (var i = 0; i < keep.length; i++) allowed[keep[i]] = 1;
  for (var j = 0; j < names.length; j++) {
    var n = names[j];
    if (allowed[n] || n.slice(0, 2) === '__') continue;
    try { delete globalThis[n]; } catch (e) {}
  }
  for (var k = 0; k < mask.length; k++) {
    var parts = mask[k].split('.');
    var obj = globalThis;
    var p = 0;
    if (parts[0] === '%TypedArray%') { obj = Object.getPrototypeOf(Int8Array); p = 1; }
    for (; p < parts.length - 1 && obj; p++) obj = obj[parts[p]];
    if (obj) { try { delete obj[parts[parts.length - 1]]; } catch (e) {} }
  }
}

function readLine() {
  for (;;) {
    var i = pending.indexOf('\n');
    if (i >= 0) {
      var line = pending.slice(0, i);
      pending = pending.slice(i + 1);
      return line;
    }
    var n;
    try {
      n = fs.readSync(0, buf, 0, buf.length, null);
    } catch (e) {
      if (e.code === 'EAGAIN') continue;
      if (e.code === 'EOF') exit(0);
      throw e;
    }
    if (n === 0) exit(0);
    pending += decoder.write(buf.subarray(0, n));
  }
}

function send(msg) {
  var data = BufferRef.from(JSON.stringify(msg) + '\n', 'utf8');
  var off = 0;
  while (off < data.length) off += fs.writeSync(1, data, off, data.length - off);
}

function handle(m) {
  if (m.op === 'eval') {
    try {
      send({ op: 'result', value: globalThis.__evaluate(m.src, m.legacy, m.text) });
    } catch (e) {
      // An empty name is an AE error worded without a type.
      var name = e && typeof e.name === 'string' ? e.name : 'Error';
      var message = e && e.message !== undefined ? e.message : String(e);
      send({ op: 'error', name: name, message: String(message) });
    }
  } else if (m.op === 'load') {
    // Node's own globals, before the prelude adds its names.
    var names = Object.getOwnPropertyNames(globalThis);
    for (var k = 0; k < m.sources.length; k++) vm.runInThisContext(m.sources[k]);
    globalThis.__ecmaVersion = m.ecma;
    restrict(names, m.keep, m.mask);
    // AE's global prints as "[object Object]" and its console has `log` only.
    try { delete globalThis[Symbol.toStringTag]; } catch (e) {}
    globalThis.console = { log: function () {} };
    send({ op: 'ok' });
  }
}

function request(msg) {
  send(msg);
  for (;;) {
    var m = JSON.parse(readLine());
    if (m.op === 'reply') return m.value;
    handle(m);
  }
}

globalThis.__py_get = function (hid, name) { return request({ op: 'get', hid: hid, name: name }); };
globalThis.__py_call = function (hid, args) { return request({ op: 'call', hid: hid, args: args }); };
globalThis.__py_text = function (hid) { return request({ op: 'text', hid: hid }); };
globalThis.__py_scope_get = function (name) { return request({ op: 'scope_get', name: name }); };
globalThis.__py_scope_has = function (name) { return request({ op: 'scope_has', name: name }); };

for (;;) handle(JSON.parse(readLine()));
