// Runs the prelude in Node and answers Python over stdin/stdout, one message
// per line. Host calls block on stdin, so they stay synchronous for the
// expression. Python may send a nested eval while this side waits for a
// reply. Each profile's expressions run in a realm of their own, out of reach
// of this file's code.
'use strict';
var fs = require('fs');
var vm = require('vm');
var StringDecoder = require('string_decoder').StringDecoder;
var exit = process.exit.bind(process);
var BufferRef = Buffer;

// Wall-clock milliseconds an evaluation may run. Python ends the process
// after 5 s of JavaScript time, so this only stops a runaway expression
// once Python is gone.
var BACKSTOP = 300000;

var decoder = new StringDecoder('utf8');
var pending = '';
var buf = BufferRef.alloc(65536);
var realms = {};
var run = new vm.Script('__evaluate(__args.src, __args.legacy, __args.text)');

// Leaves the realm with AE's globals and the prelude's `__` names only, and
// removes the built-ins AE's V8 does not have yet. Runs in the realm.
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

// The host calls, which run in the realm. A reply is parsed there, so its
// arrays and objects are the realm's own.
function glue(request) {
  var parse = JSON.parse;
  globalThis.__py_get = function (hid, name) { return parse(request({ op: 'get', hid: hid, name: name })); };
  globalThis.__py_call = function (hid, args) { return parse(request({ op: 'call', hid: hid, args: args })); };
  globalThis.__py_text = function (hid) { return parse(request({ op: 'text', hid: hid })); };
  globalThis.__py_scope_get = function (name) { return parse(request({ op: 'scope_get', name: name })); };
  globalThis.__py_scope_has = function (name) { return parse(request({ op: 'scope_has', name: name })); };
  // AE's global prints as "[object Object]" and its console has `log` only.
  try { delete globalThis[Symbol.toStringTag]; } catch (e) {}
  globalThis.console = { log: function () {} };
}

function makeRealm(m) {
  var realm = vm.createContext(vm.constants.DONT_CONTEXTIFY);
  // The realm's own globals, before the prelude adds its names.
  var names = Object.getOwnPropertyNames(realm);
  for (var k = 0; k < m.sources.length; k++) vm.runInContext(m.sources[k], realm);
  realm.__ecmaVersion = m.ecma;
  for (var i = 0; i < m.names.length; i++) realm.__HOST_NAMES[m.names[i]] = true;
  vm.runInContext('(' + restrict + ')', realm)(names, m.keep, m.mask);
  vm.runInContext('(' + glue + ')', realm)(request);
  return realm;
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

// Evaluations running, a nested one inside the outermost one's backstop.
var depth = 0;

function handle(m) {
  if (m.op === 'eval') {
    var realm = realms[m.profile];
    realm.__args = m;
    var options = depth === 0 ? { timeout: BACKSTOP } : undefined;
    depth++;
    try {
      send({ op: 'result', value: run.runInContext(realm, options) });
    } catch (e) {
      // An empty name is an AE error worded without a type.
      var name = e && typeof e.name === 'string' ? e.name : 'Error';
      var message = e && e.message !== undefined ? e.message : String(e);
      send({ op: 'error', name: name, message: String(message) });
    } finally {
      depth--;
    }
  } else if (m.op === 'realm') {
    realms[m.name] = makeRealm(m);
    send({ op: 'ok' });
  }
}

// Sends a host call and returns the text of its reply, answering the nested
// evaluations Python sends meanwhile.
function request(msg) {
  send(msg);
  for (;;) {
    var line = readLine();
    if (line.charCodeAt(0) === 82) return line.slice(1);
    handle(JSON.parse(line));
  }
}

for (;;) handle(JSON.parse(readLine()));
