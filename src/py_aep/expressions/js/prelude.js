// The expression runtime that runs in Node. It rewrites each expression (AE's
// vector maths, the legacy engine's rules) and reaches the Python host through
// __py_get(id, name), __py_call(id, args), __py_text(id), __py_scope_get(name)
// and __py_scope_has(name), which node_host.js passes to `__glue.install`.
// It runs inside one function with acorn (see `js_sources`), so none of its
// names is a global of the realm.
// Host objects travel as {"__h": id} with what the host knows of them (__o
// not callable, __f a host function, __t the type the legacy engine names),
// undefined as {"__u": 1}, NaN and Infinity as {"__n": "NaN"}.
var __py_get, __py_call, __py_text, __py_scope_get, __py_scope_has;
var __cache = new Map();
var __own = Object.prototype.hasOwnProperty;
var __proxies = {};
// The syntax the JavaScript engine's profile accepts. Newer syntax raises.
var __ecmaVersion = 2024;

function __decode(v) {
  if (v === null || typeof v !== 'object') return v;
  if (Array.isArray(v)) { for (var i = 0; i < v.length; i++) v[i] = __decode(v[i]); return v; }
  if (v.__u) return undefined;
  if (v.__e) {
    // A host error reads as AE words it, without a type name.
    var err = __aeError(v.__e);
    if (v.__m) err.__missing = true;
    throw err;
  }
  if (v.__n) return v.__n === 'NaN' ? NaN : (v.__n === 'Infinity' ? Infinity : -Infinity);
  if (v.__h !== undefined) {
    // One proxy per host object in an evaluation, so `this === thisLayer`.
    if (!__own.call(__proxies, v.__h)) __proxies[v.__h] = __proxy(v);
    return __proxies[v.__h];
  }
  var o = {};
  for (var k in v) if (Object.prototype.hasOwnProperty.call(v, k)) o[k] = __decode(v[k]);
  return o;
}

function __encode(v) {
  if (v === undefined) return { __u: 1 };
  if (typeof v === 'number') {
    if (v !== v) return { __n: 'NaN' };
    if (v === Infinity) return { __n: 'Infinity' };
    if (v === -Infinity) return { __n: '-Infinity' };
    // JSON writes -0 as 0, and the sign seeds seedRandom (AE 2026).
    if (v === 0 && 1 / v < 0) return { __n: '-0' };
    return v;
  }
  if (v === null || typeof v !== 'object') {
    if (typeof v === 'function' && v.__hid !== undefined) return { __h: v.__hid };
    // A function result reads as its source, as AE's text shows it.
    if (typeof v === 'function') return String(v);
    return v;
  }
  if (v.__hid !== undefined) return { __h: v.__hid };
  if (Array.isArray(v)) { var a = []; for (var i = 0; i < v.length; i++) a.push(__encode(v[i])); return a; }
  var o = {};
  for (var k in v) if (Object.prototype.hasOwnProperty.call(v, k)) o[k] = __encode(v[k]);
  return o;
}

function __isProxy(v) {
  return (typeof v === 'function' || (v !== null && typeof v === 'object')) && v.__hid !== undefined;
}

// A host property used as a value is its `value` member. An object with no
// value is asked once per evaluation.
var __noValue = {};
function __val(v) {
  if (__isProxy(v)) {
    var id = v.__hid;
    if (__own.call(__noValue, id)) return v;
    var r = __decode(__py_get(id, 'value'));
    if (r !== undefined) return r;
    __noValue[id] = true;
  }
  return v;
}

// An object with no value prints as the host's text, a layer or a group as
// its name, the default camera as "Default". As text, the legacy engine
// names an object by its class, a text property by its text (AE 2026).
function __prim(p, hint) {
  if (__legacy && hint === 'string' && p.__ltype && p.__ltype !== 'TextProperty') return '[object ' + p.__ltype + ']';
  var v = __val(p);
  if (v === p) return __decode(__py_text(p.__hid));
  if (__isProxy(v)) return __prim(v, hint);
  // A vector value prints as its elements.
  return v !== null && typeof v === 'object' ? String(v) : v;
}
// Members an expression adds to a host object, by host id. AE keeps them on
// a layer or a property, not on a comp, and finds them again where the same
// read gives the same object, as below (AE 2026).
var __added = {};
function __addedOf(id) { return __own.call(__added, id) ? __added[id] : null; }

var __FN_MEMBERS = { call: 1, apply: 1, bind: 1 };
var __INDEX = /^(0|[1-9][0-9]*)$/;
function __proxy(ref) {
  var id = ref.__h, plain = ref.__o === 1;
  // Most AE objects are callable (`thisLayer("Opacity")`), a comp is not. A
  // bound function has no `prototype`, `arguments` or `caller` of its own,
  // which the traps would have to report as they are.
  var target = plain ? {} : function () {}.bind(null);
  // A member read twice is the same object, so is a call made twice with
  // the same arguments on the JavaScript engine, not on the legacy one
  // (AE 2026, members added to `transform`, `layer("A")`, `key(1)`).
  var members = {}, calls = {};
  var p = new Proxy(target, {
    get: function (t, k) {
      if (k === '__hid') return id;
      if (k === '__fn') return ref.__f === 1;
      if (k === '__ltype') return ref.__t;
      if (typeof k === 'symbol') {
        if (k === Symbol.toPrimitive) return function (hint) { return __prim(p, hint); };
        // A host object is an "[object Object]" on the JavaScript engine,
        // callable or not, and named by its class on the legacy one.
        if (k === Symbol.toStringTag) return __legacy ? ref.__t : 'Object';
        return undefined;
      }
      var added = __addedOf(id);
      if (added && __own.call(added, k)) return added[k];
      if (k === 'valueOf') return function () { return __val(p); };
      if (k === 'toString') return function () { return String(__prim(p, 'string')); };
      if (k === 'prototype') return undefined;
      if (k === 'constructor') {
        var cls = __classOf(ref.__t);
        if (cls) return cls;
      }
      // Its class's name on the JavaScript engine (AE 2026).
      if (k === 'className' && !__legacy) return ref.__t;
      if (__own.call(members, k)) return members[k];
      var r = __decode(__py_get(id, String(k)));
      if (__isProxy(r)) members[k] = r;
      // A host function has a function's `call`, `apply` and `bind` (AE 2026,
      // JavaScript engine).
      if (r === undefined && ref.__f === 1 && !__legacy && __own.call(__FN_MEMBERS, k)) return Function.prototype[k];
      if (r === undefined && k !== 'value' && (__legacy || !__INDEX.test(k))) {
        // A text property stands for its string, as in sourceText.length or
        // sourceText.charCodeAt(0), the legacy engine's also for an index.
        // A vector property does not.
        var v = __val(p);
        if (typeof v === 'string') {
          // The legacy engine reads the string's ES3 members only.
          if (__legacy && !__lhas(v, String(k))) throw __missing(String(k), 'TextProperty');
          var m = v[k];
          return typeof m === 'function' ? m.bind(v) : m;
        }
      }
      return r;
    },
    has: function (t, k) {
      if (typeof k === 'symbol') return false;
      var added = __addedOf(id);
      if (added && __own.call(added, k)) return true;
      // A member that refuses to be read is there (AE 2026, a dropdown's
      // `text` on another property), a missing one is not.
      try { return __decode(__py_get(id, String(k))) !== undefined; } catch (e) { return !e.__missing; }
    },
    set: function (t, k, v) {
      // A set of an existing member is ignored, and so is a new member of
      // a comp or a footage item on the JavaScript engine (AE 2026).
      var item = ref.__t === 'Comp' || ref.__t === 'Footage';
      if ((item && !__legacy) || typeof k === 'symbol') return true;
      var exists = false;
      try { exists = __decode(__py_get(id, String(k))) !== undefined; } catch (e) {}
      if (exists) return true;
      (__addedOf(id) || (__added[id] = {}))[k] = v;
      return true;
    },
    deleteProperty: function (t, k) {
      var added = __addedOf(id);
      if (added) delete added[k];
      return true;
    },
    getPrototypeOf: function (t) {
      var cls = __classOf(ref.__t);
      return cls ? cls.prototype : Object.getPrototypeOf(t);
    },
    apply: function (t, thisArg, args) {
      var encoded = __encode(args);
      var key = __legacy ? null : JSON.stringify(encoded);
      if (key !== null && __own.call(calls, key)) return calls[key];
      var r = __decode(__py_call(id, encoded));
      if (key !== null && __isProxy(r)) calls[key] = r;
      return r;
    }
  });
  return p;
}

// Which names the host scope holds does not change during one evaluation,
// so each is asked once, and the ones it always holds never. The glue's
// own `__` names never are.
// An expression may also assign a host name, `var comp = comp("x")`. AE
// runs it where those names are plain globals, so the new value wins.
var __HOST_NAMES = {};
var __has = {};
var __local = {};
var __hostObjects = {};
// The legacy engine's own top-level names, which live in the evaluation's
// function scope rather than in this one.
var __topNames = {};
function __hostHas(k) {
  var known = __has[k];
  if (known === undefined) known = __has[k] = (__py_scope_has(k) === true);
  return known;
}
var __scope = new Proxy({}, {
  has: function (t, k) {
    if (typeof k === 'symbol') return false;
    if (k.charCodeAt(0) === 95 && k.charCodeAt(1) === 95) return false;
    if (!__legacy) return __hostHas(k);
    // The legacy engine also answers for a name nothing holds, so reading
    // it raises its missing-member error. A top-level name the host also
    // has reads the host's value until the expression sets it.
    if (__own.call(__topNames, k) && !__hostHas(k)) return false;
    if (__own.call(__local, k) || __hostHas(k) || __own.call(__LGLOBALS, k)) return true;
    return !__own.call(__LEGACY_GLOBALS, k);
  },
  get: function (t, k) {
    if (typeof k === 'symbol') return undefined;
    if (__own.call(__local, k)) return __local[k];
    if (__legacy && __own.call(__LGLOBALS, k)) return __LGLOBALS[k];
    if (__legacy && !__hostHas(k)) throw __missing(k, 'global');
    // A host name read twice is the same object, as a member is.
    if (__own.call(__hostObjects, k)) return __hostObjects[k];
    var r = __decode(__py_scope_get(String(k)));
    if (__isProxy(r)) __hostObjects[k] = r;
    return r;
  },
  set: function (t, k, v) {
    // The legacy engine ignores a set of a host name, `thisComp` or
    // `index`, and takes one of a host function like `comp` or `wiggle`,
    // and of `thisLayer` and `thisProperty` (AE 2026).
    if (__legacy && (k === 'value' || k === 'time')) return true;
    if (__legacy && !__own.call(__local, k) && __hostHas(k) && k !== 'thisLayer' && k !== 'thisProperty') {
      var cur = __decode(__py_scope_get(String(k)));
      if (!(__isProxy(cur) && cur.__fn)) return true;
    }
    __local[k] = v;
    return true;
  }
});

// ---- AE array arithmetic (measured on AE 2026, both engines) -----------
function __n(v) { return typeof v === 'boolean' ? (v ? 1 : 0) : (v === null ? 0 : Number(v)); }
function __pair(a, b, fn, op) {
  a = __val(a); b = __val(b);
  var aA = Array.isArray(a), bA = Array.isArray(b);
  if (!aA && !bA) return fn(a, b);
  if (op === '+' && (typeof a === 'string' || typeof b === 'string')) return a + b;
  if ((aA && a.length === 0) || (bA && b.length === 0)) throw __aeError(__NULL_OPERAND);
  // A scalar meeting an array may not be undefined, nor a RegExp on the
  // legacy engine (AE 2026).
  var s = aA ? (bA ? 0 : b) : a;
  if (s === undefined) throw __aeError(__NULL_OPERAND);
  if (__legacy && s instanceof RegExp) throw __aeError(__objectMsg('RegExp'));
  if (op === '*' || op === '/') {
    if (aA && a.length === 1) { a = __n(a[0]); aA = false; }
    if (bA && b.length === 1) { b = __n(b[0]); bA = false; }
    var bad = (__legacy ? 'Bad argument: ' : '');
    if (aA && bA && op === '*') throw __aeError(bad + 'one argument to mul() must be a scalar');
    if (bA && op === '/') throw __aeError(bad + 'second argument to div() must be a scalar');
    if (aA) { var ka = __n(b); return a.map(function (x) { return fn(__n(x), ka); }); }
    if (bA) { var kb = __n(a); return b.map(function (x) { return fn(kb, __n(x)); }); }
    return fn(a, b);
  }
  if (typeof a === 'string' || typeof b === 'string') throw new Error('array ' + op + ' string');
  var n = Math.max(aA ? a.length : 1, bA ? b.length : 1), out = [];
  for (var i = 0; i < n; i++) {
    var x = aA ? (i < a.length ? __n(a[i]) : 0) : (i === 0 ? __n(a) : 0);
    var y = bA ? (i < b.length ? __n(b[i]) : 0) : (i === 0 ? __n(b) : 0);
    out.push(fn(x, y));
  }
  return out;
}
var __legacy = false;
// The JavaScript engine's error for `null` under `-`, `*`, `/` (AE 2026).
var __NULL_OPERAND = 'Undefined value used in expression (could be an out of range array subscript?)';
// An error AE reports without a type name.
function __aeError(msg) { var e = new Error(msg); e.name = ''; return e; }
function __strNum(v) { return typeof v === 'string' ? Number(v) : v; }
// The class AE names for an operand its maths refuses, `null` for one it
// takes: a number, a string, a boolean, null, an array, a property with a
// number value. A text property's text joins a string. The JavaScript engine
// names every native object and function by an empty class, the legacy
// engine by its own, and takes a RegExp literal (AE 2026 and 2022, `"" +
// new RegExp("a")` is refused). `r` is `__val(v)`.
function __refusal(v, r, joins) {
  if (__isProxy(v)) {
    if (v.__fn) return __legacy ? 'Function' : '';
    return r === v || __isProxy(r) || (typeof r === 'string' && !joins) ? v.__ltype : null;
  }
  if (v === null || Array.isArray(v) || (typeof v !== 'object' && typeof v !== 'function')) return null;
  if (!__legacy) return '';
  var cls = Object.prototype.toString.call(v).slice(8, -1);
  return cls === 'RegExp' && v.__lit ? null : cls;
}
function __refuse(v, r, joins) {
  var cls = __refusal(v, r, joins);
  if (cls !== null) throw __aeError(__objectMsg(cls));
}
// An element of an array in AE's maths, its value. A one-element array
// stands for its element, a longer one is refused, and so is what the maths
// refuses, as in `[thisComp] + 1` (AE 2026).
function __element(x) {
  for (;;) {
    var r = __val(x);
    __refuse(x, r, false);
    if (!Array.isArray(r)) return r;
    if (r.length !== 1) throw __aeError('array piece can’t expand to more than one value');
    x = r[0];
  }
}
// `v`'s value `r` for AE's maths, each element of an array read once.
function __operand(v, r) {
  __refuse(v, r, false);
  if (!Array.isArray(r)) return r;
  var out = r;
  for (var i = 0; i < r.length; i++) {
    var x = __element(r[i]);
    if (x === r[i]) continue;
    if (out === r) out = r.slice();
    out[i] = x;
  }
  return out;
}
// The operands of `-`, `*` and `/`. The JavaScript engine refuses `null`,
// and a string meets an array as a number (AE 2026).
function __operands(a, b) {
  a = __operand(a, __val(a)); b = __operand(b, __val(b));
  if (!__legacy && (a === null || b === null)) throw __aeError(__NULL_OPERAND);
  if (Array.isArray(a) || Array.isArray(b)) { a = __strNum(a); b = __strNum(b); }
  return [a, b];
}
function __add(a, b) {
  if (__legacy) {
    // A string meets a property's number or array as a number, `"p=" +
    // position` is [NaN, 250] (AE 2026).
    var pa = __isProxy(a), pb = __isProxy(b);
    var ka = pa && a.__ltype === 'Key', kb = pb && b.__ltype === 'Key';
    a = __lhostOperand(a); b = __lhostOperand(b);
    // A key's value is an array here, so a string makes the sum of a scalar
    // key NaN, an error (AE 2026).
    if (ka) { a = Array.isArray(a) ? a : [a]; pa = false; }
    if (kb) { b = Array.isArray(b) ? b : [b]; pb = false; }
    // A text property joins an array as text, `sourceText + [1, 2]` is
    // "x1,2" (AE 2026).
    if (pa && typeof a === 'string' && !pb && Array.isArray(b)) return a + __lstr(b);
    if (pb && typeof b === 'string' && !pa && Array.isArray(a)) return __lstr(a) + b;
    if (pa && typeof a !== 'string' && typeof b === 'string') b = Number(b);
    if (pb && typeof b !== 'string' && typeof a === 'string') a = Number(a);
    return __ladd(a, b);
  }
  var va = __val(a), vb = __val(b);
  if (typeof va !== 'string' && typeof vb !== 'string') {
    va = __operand(a, va); vb = __operand(b, vb);
    if (va === null || vb === null) {
      throw new TypeError("Cannot read properties of null (reading 'className')");
    }
  }
  return __pair(va, vb, function (x, y) { return x + y; }, '+');
}
function __sub(a, b) { var o = __operands(a, b); return __pair(o[0], o[1], function (x, y) { return x - y; }, '-'); }
function __mul(a, b) { var o = __operands(a, b); return __pair(o[0], o[1], function (x, y) { return x * y; }, '*'); }
function __div(a, b) { var o = __operands(a, b); return __pair(o[0], o[1], function (x, y) { return x / y; }, '/'); }
function __neg(a) {
  a = __operand(a, __val(a));
  if (a === null && !__legacy) throw __aeError(__NULL_OPERAND);
  if (Array.isArray(a)) return a.map(function (x) { return -__n(x); });
  return -a;
}
function __pos(a) {
  // Only the legacy engine refuses what its maths refuses (AE 2026).
  a = __legacy ? __operand(a, __val(a)) : __val(a);
  if (Array.isArray(a)) return __legacy ? a : NaN;
  return +a;
}

// ---- the legacy engine (ExtendScript, ES3), measured on AE 2026 -----------
var __NOT_FOUND = 'is missing or does not exist. It may have been renamed, moved, deleted, ' +
  'or the name may have been mistyped';
function __missing(name, cls) {
  var e = __aeError('property or method named ‘' + name + '’ in Class ‘' + cls + '’ ' + __NOT_FOUND);
  e.__missing = true;
  return e;
}
function __objectMsg(kind) { return 'Object of type ' + kind + ' found where a Number, Array, or Property is needed'; }
function __set(names) { var o = {}; for (var i = 0; i < names.length; i++) o[names[i]] = 1; return o; }
// The global names ES3 has, which the legacy engine resolves as usual.
var __LEGACY_GLOBALS = __set(['Object', 'Function', 'Array', 'String', 'Boolean', 'Number', 'Date', 'RegExp',
  'Error', 'EvalError', 'RangeError', 'ReferenceError', 'SyntaxError', 'TypeError', 'URIError', 'Math',
  'NaN', 'Infinity', 'undefined', 'eval', 'parseInt', 'parseFloat', 'isNaN', 'isFinite', 'decodeURI',
  'decodeURIComponent', 'encodeURI', 'encodeURIComponent', 'escape', 'unescape']);
var __OBJECT_MEMBERS = ['constructor', 'hasOwnProperty', 'isPrototypeOf', 'propertyIsEnumerable',
  'toLocaleString', 'toString', 'valueOf'];
// The members each kind of value has on the legacy engine (ES3, AE 2026).
var __LEGACY_MEMBERS = {
  Object: __set(__OBJECT_MEMBERS),
  Array: __set(__OBJECT_MEMBERS.concat(['length', 'concat', 'join', 'pop', 'push', 'reverse', 'shift', 'slice',
    'sort', 'splice', 'unshift'])),
  String: __set(__OBJECT_MEMBERS.concat(['length', 'charAt', 'charCodeAt', 'concat', 'indexOf', 'lastIndexOf',
    'localeCompare', 'match', 'replace', 'search', 'slice', 'split', 'substring', 'substr', 'toLowerCase',
    'toLocaleLowerCase', 'toUpperCase', 'toLocaleUpperCase'])),
  Number: __set(__OBJECT_MEMBERS.concat(['toExponential', 'toFixed', 'toPrecision'])),
  Boolean: __set(__OBJECT_MEMBERS),
  Function: __set(__OBJECT_MEMBERS.concat(['apply', 'call', 'length', 'name', 'prototype', 'arguments'])),
  RegExp: __set(__OBJECT_MEMBERS.concat(['exec', 'test', 'source', 'global', 'ignoreCase', 'multiline',
    'lastIndex'])),
  Date: __set(__OBJECT_MEMBERS.concat(['getDate', 'getDay', 'getFullYear', 'getHours', 'getMilliseconds',
    'getMinutes', 'getMonth', 'getSeconds', 'getTime', 'getTimezoneOffset', 'getUTCDate', 'getUTCDay',
    'getUTCFullYear', 'getUTCHours', 'getUTCMilliseconds', 'getUTCMinutes', 'getUTCMonth', 'getUTCSeconds',
    'getYear', 'setDate', 'setFullYear', 'setHours', 'setMilliseconds', 'setMinutes', 'setMonth',
    'setSeconds', 'setTime', 'setUTCDate', 'setUTCFullYear', 'setUTCHours', 'setUTCMilliseconds',
    'setUTCMinutes', 'setUTCMonth', 'setUTCSeconds', 'setYear', 'toDateString', 'toGMTString',
    'toLocaleDateString', 'toLocaleTimeString', 'toTimeString', 'toUTCString'])),
  Error: __set(__OBJECT_MEMBERS.concat(['name', 'message'])),
  Math: __set(__OBJECT_MEMBERS.concat(['abs', 'acos', 'asin', 'atan', 'atan2', 'ceil', 'cos', 'exp', 'floor',
    'log', 'max', 'min', 'pow', 'random', 'round', 'sin', 'sqrt', 'tan', 'E', 'LN10', 'LN2', 'LOG10E', 'LOG2E',
    'PI', 'SQRT1_2', 'SQRT2'])),
  global: __set(__OBJECT_MEMBERS)
};
// The natives the legacy engine replaces. A member read and a global name
// both give the replacement, so every call shape runs it (`String.call`,
// `[String][0]`, an alias), and `constructor` and `instanceof` still match
// (AE 2026).
var __LNATIVE = new Map();
function __lreplace(native, fn, name) {
  Object.defineProperty(fn, 'name', { value: name });
  __LNATIVE.set(native, fn);
  return fn;
}
function __lnative(v) { return typeof v === 'function' && __LNATIVE.has(v) ? __LNATIVE.get(v) : v; }
var __LString = __lreplace(String, function (v) { return arguments.length ? __lstr(v) : ''; }, 'String');
__LString.prototype = String.prototype;
__LString.fromCharCode = String.fromCharCode;
// `Date()` is refused whatever the call shape. `Date.now()` is not.
var __LDateFn = __lreplace(Date, function () { throw __aeError(__NO_DATE); }, 'Date');
__LDateFn.prototype = Date.prototype;
__LDateFn.parse = function parse(s) { return arguments.length ? __lparse(__lstr(__val(s))) : NaN; };
__LDateFn.UTC = Date.UTC;
__LDateFn.now = Date.now;
__lreplace(Number.prototype.toString, function (radix) {
  return radix === undefined || +radix === 10 ? __lnumStr(+this) : Number.prototype.toString.call(+this, radix);
}, 'toString');
__lreplace(Number.prototype.toLocaleString, function () { return __lnumStr(+this); }, 'toLocaleString');
__lreplace(Number.prototype.toFixed, function (digits) {
  var x = +this, n = digits === undefined ? 0 : Math.trunc(+digits);
  if (!isFinite(x) || Math.abs(x) >= 1e21 || !(n >= 0 && n <= 100)) return Number.prototype.toFixed.call(x, digits);
  return (x < 0 ? '-' : '') + __halfEven(Math.abs(x), n, true);
}, 'toFixed');
__lreplace(Array.prototype.join, function (sep) { return __ljoin(this, sep === undefined ? ',' : String(sep)); }, 'join');
__lreplace(Array.prototype.toString, function () { return __ljoin(this, ','); }, 'toString');
__lreplace(Array.prototype.toLocaleString, function () { return __ljoin(this, ','); }, 'toLocaleString');
// A RegExp separator drops one trailing empty item (AE 2026 and 2022,
// `"a1b22".split(/\d+/)` is ["a", "b"]).
__lreplace(String.prototype.split, function (sep, limit) {
  var out = String.prototype.split.call(this, sep, limit);
  if (sep instanceof RegExp && out[out.length - 1] === '') out.pop();
  return out;
}, 'split');
// Without an argument `test` reads an empty text and `exec` fails (AE 2026
// and 2022, `/undefined/.test()` is false).
__lreplace(RegExp.prototype.test, function (s) {
  return RegExp.prototype.test.call(this, arguments.length ? s : '');
}, 'test');
__lreplace(RegExp.prototype.exec, function (s) {
  if (!arguments.length) throw __aeError('Syntax error');
  return RegExp.prototype.exec.call(this, s);
}, 'exec');
// A property reads as its value's text, a vector as NaN (AE 2026,
// `parseInt(opacity, 16)` is 256 at 100 %).
function __lnumText(s) {
  if (!__isProxy(s)) return s;
  var v = __val(s);
  return Array.isArray(v) ? NaN : __lstr(v);
}
var __LparseInt = __lreplace(parseInt, function (s, radix) { return parseInt(__lnumText(s), radix); }, 'parseInt');
var __LparseFloat = __lreplace(parseFloat, function (s) { return parseFloat(__lnumText(s)); }, 'parseFloat');
// The global names that read as a replacement.
var __LGLOBALS = { String: __LString, Date: __LDateFn, parseInt: __LparseInt, parseFloat: __LparseFloat };
// Statics of the built-in constructors on the legacy engine (AE 2026).
var __LEGACY_STATICS = [
  [Number, __set(['MAX_VALUE', 'MIN_VALUE', 'NaN', 'NEGATIVE_INFINITY', 'POSITIVE_INFINITY', 'isFinite', 'isNaN'])],
  [__LString, __set(['fromCharCode'])],
  [__LDateFn, __set(['parse', 'UTC', 'now'])]
];
function __lclass(v) {
  if (Array.isArray(v)) return 'Array';
  if (typeof v === 'string') return 'String';
  if (typeof v === 'number') return 'Number';
  if (typeof v === 'boolean') return 'Boolean';
  if (typeof v === 'function') return 'Function';
  if (v instanceof RegExp) return 'RegExp';
  // A legacy __LDate is a Date too, by its prototype.
  if (v instanceof Date) return 'Date';
  if (v instanceof Error) return 'Error';
  if (v === Math) return 'Math';
  if (v === __global) return 'global';
  return 'Object';
}
function __lhas(obj, k) {
  var cls = __lclass(obj);
  if (__own.call(__LEGACY_MEMBERS[cls], k)) return k in Object(obj);
  if (cls === 'String') return __INDEX.test(k) && +k < obj.length;
  if (cls === 'Array') return __INDEX.test(k) ? +k < obj.length : __own.call(obj, k);
  if (cls === 'Function') {
    for (var i = 0; i < __LEGACY_STATICS.length; i++) {
      if (__LEGACY_STATICS[i][0] === obj) return __own.call(__LEGACY_STATICS[i][1], k);
    }
    return __own.call(obj, k) && !(obj === Object || obj === Array || obj === Math || obj === Function ||
      obj === RegExp || obj === Error || obj === Boolean || obj === Date || obj === String || obj === Number);
  }
  // ES3 errors have no `cause` (AE 2026).
  if (cls === 'Error') return __own.call(obj, k) && k !== 'cause' && k !== 'stack';
  if (cls === 'Object') return k in obj && k.slice(0, 2) !== '__';
  // Math, the global object and primitives have their list only.
  return false;
}
// `obj[key]` on the legacy engine, which refuses a member the value does
// not have, an index past an array's end included.
function __lget(obj, key) {
  if (obj === null || obj === undefined) throw __aeError(String(obj) + ' is not an object');
  if (__isProxy(obj)) return obj[key];
  var k = String(key);
  if (!__lhas(obj, k)) throw __missing(k, __lclass(obj));
  if (k === 'name' && typeof obj === 'function' && obj.name === '') return 'anonymous';
  // ES3's smallest number is the smallest normal one (AE 2026).
  if (obj === Number && k === 'MIN_VALUE') return 2.2250738585072014e-308;
  return __lnative(obj[k]);
}
// A ReferenceError, though the legacy engine prints no error's type (AE 2026).
function __lfn(text) { return new ReferenceError('Function ' + text + ' is undefined'); }
function __lcall(obj, key, text) {
  var f;
  try { f = __lget(obj, key); } catch (e) { if (e.__missing) throw __lfn(text); throw e; }
  if (typeof f !== 'function') throw __lfn(text);
  // Reflect.apply, as `f.apply` would read a member of a host function.
  return Reflect.apply(f, obj, Array.prototype.slice.call(arguments, 3));
}
function __lcallId(name, get) {
  var f;
  try { f = get(); } catch (e) { if (e.__missing || e instanceof ReferenceError) throw __lfn(name); throw e; }
  if (typeof f !== 'function') throw __lfn(name);
  var args = Array.prototype.slice.call(arguments, 2);
  return Reflect.apply(f, undefined, args);
}
// A function expression called directly runs with itself as `this`.
function __lcallSelf(f) { return Reflect.apply(f, f, Array.prototype.slice.call(arguments, 1)); }
function __lnew(name, get) {
  var F;
  // A missing name and a host class are a ReferenceError (AE 2026).
  try { F = get(); } catch (e) {
    if (e.__missing || e instanceof ReferenceError) throw new ReferenceError(name + ' does not have a constructor');
    throw e;
  }
  if (typeof F !== 'function' || __LCLASSES[F.name] === F) throw new ReferenceError(name + ' does not have a constructor');
  var args = Array.prototype.slice.call(arguments, 2);
  if (F === __LDateFn) return __ldateNew(args);
  return Reflect.construct(F === __LString ? String : F, args);
}
// The legacy engine's layers and properties are plain objects.
function __ltypeof(v) { return __isProxy(v) ? (v.__fn ? 'function' : 'object') : typeof v; }
function __ltypeofId(get) {
  try { return __ltypeof(get()); } catch (e) {
    if (e.__missing || e instanceof ReferenceError) return 'undefined';
    throw e;
  }
}
function __ltypeofMember(obj, key) {
  try { return __ltypeof(__lget(obj, key)); } catch (e) { if (e.__missing) return 'undefined'; throw e; }
}
// The top-level `this` is the layer.
function __lthis() { return __scope.thisLayer; }
// What `catch` binds for a missing member.
function __lcaught(e) {
  if (e && e.__missing) return new Error('#SpecialExpressionErrorGroupingTag#' + e.message);
  return e;
}
// A number as the legacy engine prints it, 14 decimals below 1, else 15
// significant digits, trailing zeros dropped (AE 2026, 3619 of 3648 pairs).
function __lnumStr(x) {
  if (x !== x || !isFinite(x) || x === 0) return String(x);
  // Below 1e-6 the exponent form, `1e-7` (AE 2026).
  var a = Math.abs(x);
  var s = (x < 0 ? '-' : '') + (a < 1 && a >= 1e-6 ? __halfEven(a, 14, true) : __halfEven(a, 15, false));
  var e = s.indexOf('e');
  var m = e < 0 ? s : s.slice(0, e);
  if (m.indexOf('.') >= 0) m = m.replace(/0+$/, '').replace(/\.$/, '');
  return m + (e < 0 ? '' : s.slice(e));
}
// A positive `a` to `n` decimals or significant digits as the legacy
// engine rounds it, a tie to the even digit where toFixed and toPrecision
// round it up (AE 2026, `(0.125).toFixed(2)` is 0.12).
var __f64 = new Float64Array(1), __u64 = new BigUint64Array(__f64.buffer);
function __digits(s) { return s.replace(/e.*$/, '').replace('.', ''); }
function __halfEven(a, n, fixed) {
  var s = fixed ? a.toFixed(n) : a.toPrecision(n);
  var kept = __digits(s);
  var all = __digits(fixed ? a.toFixed(Math.min(100, n + 25)) : a.toPrecision(Math.min(100, n + 25)));
  if (!/^50*$/.test(all.slice(kept.length)) || +kept[kept.length - 1] % 2 === 0) return s;
  // The double just below rounds down.
  __f64[0] = a;
  __u64[0] -= 1n;
  return fixed ? __f64[0].toFixed(n) : __f64[0].toPrecision(n);
}
function __lstr(v) {
  if (typeof v === 'number') return __lnumStr(v);
  if (Array.isArray(v)) return __ljoin(v, ',');
  if (typeof v === 'function') return __lfnText(v);
  return String(v);
}
// The text the expression's functions were written as, by the text they
// run as.
var __fnSources = {};
// A script's function prints as written between carriage returns (AE 2026
// and 2022, `String(function () {})`).
function __lfnText(f) {
  var s = Function.prototype.toString.call(f);
  if (f.toString !== Function.prototype.toString || /\[native code\] \}$/.test(s)) return String(f);
  return '\r' + (__own.call(__fnSources, s) ? __fnSources[s] : s) + '\r';
}
function __ljoin(arr, sep) {
  var out = '';
  for (var i = 0; i < arr.length; i++) {
    if (i) out += sep;
    if (arr[i] !== null && arr[i] !== undefined) out += __lstr(arr[i]);
  }
  return out;
}
// ---- the legacy engine's Date (AE 2026) ------------------------------------
// The standard offset all year before 1970, daylight saving time by the
// system's current rules from 1970 on, its own text forms, no ISO parsing,
// and times past the ECMAScript range kept.
var __DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
var __LDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
var __MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
var __LOWER_MONTHS = __MONTHS.map(function (m) { return m.toLowerCase(); });
var __LMONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
  'October', 'November', 'December'];
var __NO_DATE = 'Can’t use Date() in After Effects to get current date. ' +
  'You can use the constructor with arguments';
var __STD = (function () {
  var y = new Date().getFullYear();
  return -Math.max(new Date(y, 0, 1).getTimezoneOffset(), new Date(y, 6, 1).getTimezoneOffset()) * 60000;
})();
function __fields(t) {
  var d = new Date(t);
  return [d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), d.getUTCHours(), d.getUTCMinutes(),
    d.getUTCSeconds(), d.getUTCMilliseconds(), d.getUTCDay()];
}
// A time from its fields, years 0-99 left as they are.
function __makeTime(f) {
  var d = new Date(0);
  d.setUTCFullYear(f[0], f[1], f[2]);
  d.setUTCHours(f[3], f[4], f[5], f[6]);
  return d.getTime();
}
function __isLeap(y) { return y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0); }
// A year of 2008-2035 with the same length and first weekday, which the
// current rules of the zone govern.
function __recentYear(y) {
  var wd = __fields(__makeTime([y, 0, 1, 0, 0, 0, 0]))[7];
  for (var r = 2008; r < 2036; r++) {
    if (__isLeap(r) === __isLeap(y) && __fields(__makeTime([r, 0, 1, 0, 0, 0, 0]))[7] === wd) return r;
  }
  return y;
}
// Daylight saving time at `x`, the standard local time read as UTC.
function __ldst(x) {
  var f = __fields(x);
  if (!(f[0] >= 1970)) return 0;
  f[0] = __recentYear(f[0]);
  return -new Date(__makeTime(f)).getTimezoneOffset() * 60000 > __STD ? 3600000 : 0;
}
function __llocal(t) { return t + __STD + __ldst(t + __STD); }
function __lutc(local) { return isFinite(local) ? local - __STD - __ldst(local) : NaN; }
function __lclip(t) { return isFinite(t) ? Math.trunc(t) + 0 : NaN; }
function __pad(n) { return (n < 10 ? '0' : '') + n; }
function __LDate(t) { this.__t = t; }
function __ldOffsetText(t) {
  var m = -Math.trunc((t - __llocal(t)) / 60000);
  var a = Math.abs(m);
  return 'GMT' + (m >= 0 ? '+' : '-') + __pad(Math.floor(a / 60)) + __pad(a % 60);
}
function __ldDate(t) {
  var f = __fields(__llocal(t));
  return __DAYS[f[7]] + ' ' + __MONTHS[f[1]] + ' ' + __pad(f[2]) + ' ' + f[0];
}
function __ldTime(t) {
  var f = __fields(__llocal(t));
  return __pad(f[3]) + ':' + __pad(f[4]) + ':' + __pad(f[5]) + ' ' + __ldOffsetText(t);
}
var __LDATE_METHODS = {
  getTime: function () { return this.__t; },
  valueOf: function () { return this.__t; },
  getTimezoneOffset: function () { return this.__t !== this.__t ? NaN : Math.trunc((this.__t - __llocal(this.__t)) / 60000); },
  setTime: function (v) { this.__t = __lclip(+__val(v)); return this.__t; },
  setYear: function (v) {
    var y = +__val(v);
    if (y !== y) { this.__t = NaN; return NaN; }
    y = Math.trunc(y);
    if (y >= 0 && y <= 99) y += 1900;
    var f = __fields(this.__t !== this.__t ? 0 : __llocal(this.__t));
    f[0] = y;
    this.__t = __lclip(__lutc(__makeTime(f)));
    return this.__t;
  },
  toString: function () { return this.__t !== this.__t ? 'Invalid Date' : __ldDate(this.__t) + ' ' + __ldTime(this.__t); },
  toDateString: function () { return this.__t !== this.__t ? 'Invalid Date' : __ldDate(this.__t); },
  toTimeString: function () { return this.__t !== this.__t ? '' : __ldTime(this.__t); },
  toUTCString: function () {
    if (this.__t !== this.__t) return 'NaN';
    var f = __fields(this.__t);
    return __LDAYS[f[7]] + ', ' + __pad(f[2]) + ' ' + __MONTHS[f[1]] + ' ' + f[0] + ' ' +
      __pad(f[3]) + ':' + __pad(f[4]) + ':' + __pad(f[5]) + ' GMT';
  },
  toLocaleDateString: function () {
    if (this.__t !== this.__t) return 'NaN';
    var f = __fields(__llocal(this.__t));
    return __LDAYS[f[7]] + ', ' + __LMONTHS[f[1]] + ' ' + __pad(f[2]) + ' ' + f[0];
  },
  toLocaleTimeString: function () {
    if (this.__t !== this.__t) return 'NaN';
    var f = __fields(__llocal(this.__t));
    return __pad(f[3]) + ':' + __pad(f[4]) + ':' + __pad(f[5]);
  },
  toLocaleString: function () {
    if (this.__t !== this.__t) return 'NaN';
    return this.toLocaleDateString() + ' ' + this.toLocaleTimeString();
  }
};
__LDATE_METHODS.toGMTString = __LDATE_METHODS.toUTCString;
['FullYear', 'Month', 'Date', 'Day', 'Hours', 'Minutes', 'Seconds', 'Milliseconds'].forEach(function (name, i) {
  var at = [0, 1, 2, 7, 3, 4, 5, 6][i];
  __LDATE_METHODS['get' + name] = function () { return this.__t !== this.__t ? NaN : __fields(__llocal(this.__t))[at]; };
  __LDATE_METHODS['getUTC' + name] = function () { return this.__t !== this.__t ? NaN : __fields(this.__t)[at]; };
});
__LDATE_METHODS.getYear = function () { return this.__t !== this.__t ? NaN : __fields(__llocal(this.__t))[0] - 1900; };
// In `setHours(h, m, s, ms)` and its kin the fields from `first` on take the
// arguments given, the others keep their value.
[['Milliseconds', 6, 1], ['Seconds', 5, 2], ['Minutes', 4, 3], ['Hours', 3, 4], ['Date', 2, 1],
 ['Month', 1, 2], ['FullYear', 0, 3]].forEach(function (spec) {
  [true, false].forEach(function (local) {
    __LDATE_METHODS[(local ? 'set' : 'setUTC') + spec[0]] = function () {
      var base = this.__t;
      if (base !== base) {
        if (spec[1] !== 0) { this.__t = NaN; return NaN; }
        base = 0;
      } else if (local) {
        base = __llocal(base);
      }
      var f = __fields(base);
      for (var i = 0; i < spec[2]; i++) if (i === 0 || i < arguments.length) f[spec[1] + i] = +__val(arguments[i]);
      var t = __makeTime(f);
      this.__t = __lclip(local ? __lutc(t) : t);
      return this.__t;
    };
  });
});
// It passes for a Date by `instanceof Date`, its constructor, its class, and
// its text where a primitive is wanted without a hint.
__LDate.prototype = Object.create(Date.prototype);
for (var __m in __LDATE_METHODS) __LDate.prototype[__m] = __LDATE_METHODS[__m];
__LDate.prototype.constructor = Date;
__LDate.prototype[Symbol.toStringTag] = 'Date';
__LDate.prototype[Symbol.toPrimitive] = function (hint) { return hint === 'number' ? this.__t : this.toString(); };
// Month names, three numbers, times with `:`, AM/PM and GMT/UTC offsets.
// Local time without a zone, `T` and `Z` ignored.
function __lparse(text) {
  var s = String(text).replace(/\([^)]*\)/g, ' ');
  // A text without a digit is local midnight, 1 January 1970 (AE 2026).
  if (!/\d/.test(s)) return __lutc(0);
  var toks = s.match(/[A-Za-z]+|\d+:\d+(?::\d+)?|\d+|[+-]\d+|\S/g) || [];
  var numbers = [], month = null, clock = null, zone = null, pm = null;
  for (var i = 0; i < toks.length; i++) {
    var tok = toks[i], low = tok.toLowerCase();
    if (/^[a-z]/i.test(tok)) {
      if (low === 'am' || low === 'pm') pm = low === 'pm';
      else if (low === 'gmt' || low === 'utc' || low === 'ut') zone = 0;
      else if (low === 't' || low === 'z') continue;
      else if (month === null && __LOWER_MONTHS.indexOf(low.slice(0, 3)) >= 0) {
        month = __LOWER_MONTHS.indexOf(low.slice(0, 3));
      } else if (['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'].indexOf(low.slice(0, 3)) >= 0) continue;
      else return NaN;
    } else if (tok.indexOf(':') >= 0) {
      clock = tok;
    } else if ((tok[0] === '+' || tok[0] === '-') && tok.length > 1) {
      // A number after `+` is an offset wherever it stands (AE 2026,
      // `+002020-01-01` is NaN).
      if (zone !== null || clock !== null || tok[0] === '+') {
        var v = parseInt(tok.slice(1), 10);
        var hours = tok.length > 3 ? Math.floor(v / 100) : v, minutes = tok.length > 3 ? v % 100 : 0;
        zone = (tok[0] === '+' ? 1 : -1) * (hours * 60 + minutes) * 60000;
      } else {
        numbers.push(tok.slice(1));
      }
    } else if (/^\d+$/.test(tok)) {
      numbers.push(tok);
    }
  }
  var year, date, wraps = false;
  // A fraction of a second or an offset after the time adds a number, and
  // AE reads none of them. A two-digit year is in the 1900s (AE 2026).
  if (month !== null) {
    if (!numbers.length || numbers.length > 2) return NaN;
    if (numbers.length === 1) numbers.push('2001');
    var a = numbers[0], b = numbers[1];
    if (+a > 31 || a.length > 2) { year = +a; date = +b; } else {
      date = +a; year = +b;
      if (b.length <= 2) year += 1900;
    }
  } else if (numbers.length === 1) {
    // A lone number up to 31 is a day of January 1970, a larger one a year
    // (AE 2026, `"5"` and `"99"`).
    var n = +numbers[0];
    if (n <= 31) { year = 1970; date = n; } else { year = n < 100 ? 1900 + n : n; date = 1; }
    month = 0;
  } else {
    if (numbers.length !== 3) return NaN;
    var p = +numbers[0], q = +numbers[1], r = +numbers[2];
    year = r < 100 ? 1900 + r : r;
    if (p > 12) {
      // Led by a number past 12, they read as day + 1, month index and
      // year, or as month, day and year when the second passes 11, the
      // overflow carried (AE 2026 and 2022, `2020-01-15` is 11 August 1920,
      // `31/12/2020` 12 July 2022).
      if (q <= 11) { month = q; date = p - 1; } else { month = p - 1; date = q; }
      wraps = true;
    } else {
      month = p - 1; date = q;
    }
  }
  if (!wraps && !(month >= 0 && month <= 11 && date >= 1 && date <= 31)) return NaN;
  var hour = 0, minute = 0, second = 0;
  if (clock) {
    var parts = clock.split(':');
    hour = +parts[0]; minute = +parts[1];
    if (parts.length > 2) second = +parts[2];
  }
  if (pm !== null) {
    if (hour > 12) return NaN;
    hour = hour % 12 + (pm ? 12 : 0);
  }
  var t = __makeTime([year, month, date, hour, minute, second, 0]);
  var out = zone === null ? __lutc(t) : t - zone;
  return isFinite(out) && Math.abs(out) <= 8.64e15 ? Math.trunc(out) : NaN;
}
function __ldateNew(args) {
  if (!args.length) throw __aeError(__NO_DATE);
  if (args.length === 1) {
    var v = args[0];
    if (v instanceof __LDate) return new __LDate(v.__t);
    v = Array.isArray(v) ? __lstr(v) : __val(v);
    if (typeof v === 'string') return new __LDate(__lparse(v));
    return new __LDate(__lclip(+v));
  }
  var f = [];
  for (var i = 0; i < 7; i++) f.push(i < args.length ? +__val(args[i]) : (i === 2 ? 1 : 0));
  // A year below 100, a negative one too, counts from 1900, and a negative
  // month wraps within its year (AE 2026, `new Date(-1, 0, 1)` is 1899 and
  // `new Date(2020, -1, 1)` December 2020).
  if (f[0] === f[0] && Math.trunc(f[0]) <= 99) f[0] = 1900 + Math.trunc(f[0]);
  if (f[1] < 0) f[1] = ((Math.trunc(f[1]) % 12) + 12) % 12;
  return new __LDate(__lclip(__lutc(__makeTime(f))));
}
// A host object under the legacy engine's `+` stands for its value, and
// one with no plain value is refused (AE 2026).
function __lhostOperand(v) {
  if (!__isProxy(v)) return v;
  var r = __val(v);
  __refuse(v, r, true);
  return r;
}
// An array meeting a string under the legacy engine's `+`. An undefined
// element is an error, the others are read as in its maths (AE 2026).
function __ljoinOperand(v) {
  if (!Array.isArray(v)) return v;
  var out = [];
  for (var i = 0; i < v.length; i++) {
    if (v[i] === undefined) throw __aeError(__NULL_OPERAND);
    out.push(__element(v[i]));
  }
  return out;
}
// On the legacy engine `+` meets an array with a string as a number, and a
// one-element array as its element (`"2" + [1, 2]` is [3, 2]). Joined with a
// string it still refuses an object (AE 2026).
function __ladd(a, b) {
  a = __lreText(a); b = __lreText(b);
  var joins = typeof a === 'string' || typeof b === 'string';
  if (joins) {
    __refuse(a, a, true); __refuse(b, b, true);
  } else {
    a = __operand(a, a); b = __operand(b, b);
  }
  if (joins && (Array.isArray(a) || Array.isArray(b))) {
    a = __ljoinOperand(a); b = __ljoinOperand(b);
    if (Array.isArray(a) && a.length === 1) a = a[0];
    if (Array.isArray(b) && b.length === 1) b = b[0];
    // A sum that holds NaN is an error (AE 2026, `"v=" + [0, 0]`).
    var out = __pair(__strNum(a), __strNum(b), function (x, y) { return x + y; }, '+');
    if (out !== out || (Array.isArray(out) && out.some(function (x) { return x !== x; }))) {
      throw __aeError('invalid numeric result (divide by zero?)');
    }
    return out;
  }
  if (joins) return __lstr(a) + __lstr(b);
  return __pair(a, b, function (x, y) { return x + y; }, '+');
}
// A RegExp literal written as an operand of the maths, which the legacy
// engine takes, `+` as its source, a carriage return and its flags. A RegExp
// from elsewhere is refused (AE 2026 and 2022, `"x" + /ab+c/i` is "xab+c\ri",
// `/x/ + 1` "x\r1", `/x/ - 1` NaN).
function __lre(re) { Object.defineProperty(re, '__lit', { value: true }); return re; }
function __lreOperand(node) {
  // The last of a comma list too, `(0, /x/) - 1` is NaN.
  if (node.type === 'SequenceExpression') {
    var last = node.expressions.length - 1;
    node.expressions[last] = __lreOperand(node.expressions[last]);
    return node;
  }
  return node.type === 'Literal' && node.regex ? __spanOf(__call('__lre', [node]), node) : node;
}
function __lreText(v) { return v instanceof RegExp && v.__lit ? v.source + '\r' + v.flags : v; }

// ---- source rewrite, operators on arrays become helper calls ------------
var __OPS = { '+': '__add', '-': '__sub', '*': '__mul', '/': '__div' };
// A node built to replace another takes its place in the source text.
function __spanOf(repl, orig) {
  if (repl !== orig && repl.start === undefined && orig.start !== undefined) {
    repl.start = orig.start; repl.end = orig.end; repl.__syn = true;
  }
  return repl;
}
function __walk(node, fn) {
  if (!node || typeof node !== 'object') return node;
  if (Array.isArray(node)) { for (var i = 0; i < node.length; i++) node[i] = __walk(node[i], fn); return node; }
  for (var k in node) {
    if (k === 'loc' || k === 'start' || k === 'end') continue;
    var v = node[k];
    if (v && typeof v === 'object') node[k] = __walk(v, fn);
  }
  return __spanOf(fn(node), node);
}
function __call(name, args) {
  return { type: 'CallExpression', callee: { type: 'Identifier', name: name }, arguments: args, optional: false };
}
var __LOOPS = { WhileStatement: 1, DoWhileStatement: 1, ForStatement: 1, ForInStatement: 1, ForOfStatement: 1 };
// Code built from a string at run time meets the same syntax level.
function __level() { return __legacy ? 2017 : __ecmaVersion; }
function __acornMessage(e) { return String(e.message).replace(/ \(\d+:\d+\)$/, ''); }
function __checkSrc(src) {
  if (typeof src !== 'string') return src;
  var ast;
  try { ast = acorn.parse(src, { ecmaVersion: __level() }); } catch (e) { throw new SyntaxError(__acornMessage(e)); }
  // On the legacy engine what the code declares at its top level is found
  // as the expression's own top-level names are.
  if (__legacy) {
    __src = src;
    __lcheckAll(ast);
    var name = __textEval ? __topConst(ast) : null;
    if (name) __lredeclared(name);
    for (var i = 0; i < ast.body.length; i++) {
      var s = ast.body[i];
      if (s.type === 'FunctionDeclaration') __topNames[s.id.name] = 1;
      if (s.type !== 'VariableDeclaration') continue;
      for (var d = 0; d < s.declarations.length; d++) {
        if (s.declarations[d].id.type === 'Identifier') __topNames[s.declarations[d].id.name] = 1;
      }
    }
  }
  return src;
}
function __makeRe(pattern, flags) {
  if (__legacy && flags !== undefined && /[^gim]/.test(String(flags))) throw new SyntaxError('invalid regular expression flag');
  var re = flags === undefined ? new RegExp(pattern) : new RegExp(pattern, flags);
  try { acorn.parse('/' + re.source + '/' + re.flags, { ecmaVersion: __level() }); } catch (e) { throw new SyntaxError(__acornMessage(e)); }
  return re;
}
// ---- legacy engine rewrite ----------------------------------------------
// Syntax ES3 lacks and the legacy engine refuses (AE 2026). It takes
// trailing commas and `const`, so acorn parses at ES2017 and this check
// does the rest.
var __LEGACY_REFUSED = __set(['ArrowFunctionExpression', 'TemplateLiteral', 'TaggedTemplateExpression',
  'ClassDeclaration', 'ClassExpression', 'ArrayPattern', 'ObjectPattern', 'AssignmentPattern', 'RestElement',
  'SpreadElement', 'ForOfStatement', 'YieldExpression', 'AwaitExpression', 'Super', 'MetaProperty']);
function __lcheck(node) {
  var t = node.type;
  if (__own.call(__LEGACY_REFUSED, t) || (t === 'VariableDeclaration' && node.kind === 'let') ||
      (t === 'Property' && (node.kind !== 'init' || node.method || node.shorthand || node.computed)) ||
      ((t === 'FunctionExpression' || t === 'FunctionDeclaration') && (node.generator || node.async)) ||
      (t === 'BinaryExpression' && node.operator === '**') || (t === 'AssignmentExpression' && node.operator === '**=') ||
      (t === 'Literal' && node.regex && (/[^gim]/.test(node.regex.flags) || __lbadPattern(node.regex.pattern))) ||
      (t === 'Literal' && typeof node.value === 'number' && /^0[bBoO]/.test(node.raw)) ||
      (t === 'CatchClause' && !node.param)) {
    throw new SyntaxError('Syntax error');
  }
  if ((t === 'ForInStatement' && __isConst(node.left)) || (t === 'ForStatement' && node.init && __isConst(node.init))) {
    throw new SyntaxError('Illegal use of reserved word');
  }
}
// The same check over the code `eval` runs (AE 2026 and 2022, `let`).
function __lcheckAll(node) {
  if (Array.isArray(node)) {
    for (var i = 0; i < node.length; i++) __lcheckAll(node[i]);
    return;
  }
  if (!__isNode(node)) return;
  __lcheck(node);
  for (var k in node) {
    var v = node[k];
    if (Array.isArray(v) || __isNode(v)) __lcheckAll(v);
  }
}
// A pattern ES3 refuses, a `/` in a class or a `\8` or `\9` past the
// groups (AE 2026 and 2022).
function __lbadPattern(p) {
  var groups = 0, highest = 0, inClass = false;
  for (var i = 0; i < p.length; i++) {
    var c = p[i];
    if (c === '\\') {
      if (!inClass && (p[i + 1] === '8' || p[i + 1] === '9')) highest = Math.max(highest, +/^\d+/.exec(p.slice(i + 1))[0]);
      i++;
    } else if (inClass) {
      if (c === '/') return true;
      if (c === ']') inClass = false;
    } else if (c === '[') {
      inClass = true;
    } else if (c === '(' && p[i + 1] !== '?') {
      groups++;
    }
  }
  return highest > groups;
}
// `src` with the RegExp literal whose pattern starts at `pos` made one that
// matches nothing. The legacy engine compiles a group ES3 lacks into such a
// RegExp (AE 2026 and 2022, `/(?<=a)b/.test("ab")` is false).
function __neverMatch(src, pos) {
  var i = pos, inClass = false;
  for (; i < src.length; i++) {
    var c = src[i];
    if (c === '\\') i++;
    else if (c === '[') inClass = true;
    else if (c === ']') inClass = false;
    else if (c === '/' && !inClass) break;
  }
  return src.slice(0, pos) + '(?!)' + src.slice(i);
}
// The legacy engine reads a top-level `const` as a `var` that neither an
// assignment nor a `var` sets again, and refuses a `const` in a function
// when it runs (AE 2026 and 2022). Each `const` is parsed as this marked
// `var`.
var __CONST_MARK = 'var/*const*/';
function __constAsVar(src) {
  var out = '', pos = 0, prev = null;
  try {
    var tokens = acorn.tokenizer(src, { ecmaVersion: __level() });
    for (var t = tokens.getToken(); t.type !== acorn.tokTypes.eof; t = tokens.getToken()) {
      var before = prev;
      prev = t.type;
      if (t.type !== acorn.tokTypes._const) continue;
      // Not a member name, `x.const` or `{const: 1}`.
      if (before === acorn.tokTypes.dot || /^\s*:/.test(src.slice(t.end))) continue;
      out += src.slice(pos, t.start) + __CONST_MARK;
      pos = t.end;
    }
  } catch (e) {
    // The tokens before one acorn cannot read, the parse reports it.
  }
  return out + src.slice(pos);
}
// A `const`, marked in the expression's rewritten source, plain in code `eval`
// runs.
function __isConst(node) {
  return node.type === 'VariableDeclaration' && (node.kind === 'const' || __src.startsWith(__CONST_MARK, node.start));
}
// The top-level `const` names of the expression being rewritten.
var __constNames = {};
// A `var` of a top-level `const` name keeps its value, an assignment gives
// its value without setting it and `a++` leaves it (AE 2026).
function __lkeep(value, kept) { return kept; }
function __lvalue(value) { return value; }
function __lredeclared(name) { throw __aeError(name + ' redeclared'); }
// A top-level `const` run a second time is refused, and so is every one on
// a Source Text, its own or one its `eval` runs (AE 2026, "c redeclared"
// in a loop, and AE 2022 on Source Text).
var __textEval = false;
var __constsRun = {};
function __lconstInit(name, value) {
  if (__textEval || __own.call(__constsRun, name)) __lredeclared(name);
  __constsRun[name] = 1;
  return value;
}
// The name the first `const` outside a function declares, null for none.
function __topConst(node) {
  if (Array.isArray(node)) {
    for (var i = 0; i < node.length; i++) {
      var found = __topConst(node[i]);
      if (found) return found;
    }
    return null;
  }
  if (!__isNode(node) || node.type === 'FunctionDeclaration' || node.type === 'FunctionExpression') return null;
  if (node.type === 'VariableDeclaration' && node.kind === 'const') return node.declarations[0].id.name;
  for (var k in node) {
    var v = node[k];
    if (!Array.isArray(v) && !__isNode(v)) continue;
    var name = __topConst(v);
    if (name) return name;
  }
  return null;
}
// Marks what the rewrite needs to know from above, the member reads that
// are targets, the top-level `this` and a `continue` that leaves a switch,
// and collects the top-level names.
function __lprep(node, ctx) {
  if (Array.isArray(node)) { for (var i = 0; i < node.length; i++) __lprep(node[i], ctx); return; }
  if (!__isNode(node)) return;
  __lcheck(node);
  var t = node.type;
  if (t === 'ThisExpression' && !ctx.fn) node.__topThis = true;
  if (t === 'AssignmentExpression' || t === 'ForInStatement') { if (node.left.type === 'MemberExpression') node.left.__keep = true; }
  if (t === 'UpdateExpression' || (t === 'UnaryExpression' && (node.operator === 'delete' || node.operator === 'typeof'))) {
    if (node.argument.type === 'MemberExpression') node.argument.__keep = true;
  }
  if ((t === 'CallExpression' || t === 'NewExpression') && node.callee.type === 'MemberExpression') {
    node.callee.__keep = true;
    // As written, before the rewrite turns its object into a helper call.
    node.callee.__text = __calleeText(node.callee);
  }
  // A `continue` in a switch leaves the switch only (AE 2026).
  if (t === 'ContinueStatement' && !node.label && ctx.breaks[ctx.breaks.length - 1] === 'switch') node.__toBreak = true;
  if (ctx.fn && __isConst(node)) node.__redeclared = true;
  if (!ctx.fn && t === 'VariableDeclaration') {
    var isConst = __isConst(node);
    for (var d = 0; d < node.declarations.length; d++) {
      var decl = node.declarations[d];
      if (decl.id.type !== 'Identifier') continue;
      ctx.top[decl.id.name] = 1;
      if (isConst) { __constNames[decl.id.name] = 1; decl.__const = true; }
      decl.__top = true;
    }
  }
  if (!ctx.fn && t === 'AssignmentExpression' && node.left.type === 'Identifier') node.__top = true;
  if (!ctx.fn && t === 'UpdateExpression' && node.argument.type === 'Identifier') node.__top = true;
  // An assignment in a function to a name it does not declare, which may be
  // a top-level `const`.
  if (ctx.fn && t === 'AssignmentExpression' && node.left.type === 'Identifier' && !__own.call(ctx.locals, node.left.name)) {
    node.__outer = true;
  }
  if (!ctx.fn && t === 'FunctionDeclaration') ctx.top[node.id.name] = 1;
  var inner = ctx;
  if (t === 'FunctionDeclaration' || t === 'FunctionExpression') {
    var locals = Object.assign({}, ctx.locals);
    if (t === 'FunctionExpression' && node.id) locals[node.id.name] = 1;
    for (var p = 0; p < node.params.length; p++) {
      if (node.params[p].type === 'Identifier') locals[node.params[p].name] = 1;
    }
    __declared(node.body, locals);
    inner = { fn: true, breaks: [], top: ctx.top, locals: locals };
  } else if (__LOOPS[t]) {
    inner = { fn: ctx.fn, breaks: ctx.breaks.concat(['loop']), top: ctx.top, locals: ctx.locals };
  } else if (t === 'SwitchStatement') {
    inner = { fn: ctx.fn, breaks: ctx.breaks.concat(['switch']), top: ctx.top, locals: ctx.locals };
  }
  for (var k in node) {
    if (k === 'type' || k === 'start' || k === 'end' || k === 'loc') continue;
    var v = node[k];
    if (Array.isArray(v) || __isNode(v)) __lprep(v, inner);
  }
}
// The names the code declares with `var`, `function` or `catch`, added to
// `out`, those of the functions inside it left out.
function __declared(node, out) {
  if (Array.isArray(node)) {
    for (var i = 0; i < node.length; i++) __declared(node[i], out);
    return;
  }
  if (!__isNode(node) || node.type === 'FunctionExpression') return;
  if (node.type === 'FunctionDeclaration') { out[node.id.name] = 1; return; }
  if (node.type === 'VariableDeclarator' && node.id.type === 'Identifier') out[node.id.name] = 1;
  if (node.type === 'CatchClause' && node.param && node.param.type === 'Identifier') out[node.param.name] = 1;
  for (var k in node) {
    var v = node[k];
    if (Array.isArray(v) || __isNode(v)) __declared(v, out);
  }
}
function __lit(v) { return { type: 'Literal', value: v, raw: JSON.stringify(v) }; }
function __key(m) { return m.computed ? m.property : __lit(m.property.name); }
function __thunk(expr) {
  return { type: 'FunctionExpression', id: null, params: [], generator: false, async: false, expression: false,
    body: { type: 'BlockStatement', body: [{ type: 'ReturnStatement', argument: expr }] } };
}
// A callee as AE prints it when it is not a function, `x["k"]` as `x.k`,
// no spaces, a call as `f()` (AE 2026).
function __calleeText(n) {
  switch (n.type) {
    case 'Identifier': return n.name;
    case 'ThisExpression': return 'this';
    case 'Literal': return n.raw !== undefined ? n.raw : String(n.value);
    case 'MemberExpression':
      var key;
      if (!n.computed) key = '.' + n.property.name;
      else if (n.property.type === 'Literal' && typeof n.property.value === 'string') key = '.' + n.property.value;
      else key = '[' + __calleeText(n.property) + ']';
      return __calleeText(n.object) + key;
    case 'CallExpression': return __calleeText(n.callee) + '()';
    case 'ArrayExpression': return '[' + n.elements.map(function (e) { return e ? __calleeText(e) : ''; }).join(',') + ']';
    case 'ObjectExpression':
      return '{' + n.properties.map(function (p) { return __calleeText(p.key) + ':' + __calleeText(p.value); }).join(',') + '}';
  }
  return '(intermediate value)';
}
// A string literal as ES3 reads it, with no `\u{...}`, so `\u{` stands for `u{`.
function __legacyString(raw) {
  return Function('return ' + raw.replace(/(^|[^\\])((?:\\\\)*)\\u\{/g, '$1$2u{'))();
}
function __lrewrite(node) {
  var t = node.type;
  if (t === 'ThisExpression' && node.__topThis) return __call('__lthis', []);
  if (t === 'VariableDeclaration' && node.__redeclared) {
    return __stmt(__call('__lredeclared', [__lit(node.declarations[0].id.name)]));
  }
  if (t === 'VariableDeclarator' && node.__const && node.init) {
    node.init = __spanOf(__call('__lconstInit', [__lit(node.id.name), node.init]), node.init);
    return null;
  }
  if (t === 'VariableDeclarator' && node.__top && __own.call(__constNames, node.id.name) && node.init) {
    node.init = __spanOf(__call('__lkeep', [node.init, { type: 'Identifier', name: node.id.name }]), node.init);
    return null;
  }
  if (t === 'AssignmentExpression' && node.__top && __own.call(__constNames, node.left.name)) {
    if (node.operator !== '=') return __call('__lredeclared', [__lit(node.left.name)]);
    return __call('__lvalue', [node.right]);
  }
  if (t === 'UpdateExpression' && node.__top && __own.call(__constNames, node.argument.name)) {
    return __call('__lvalue', [node.argument]);
  }
  if (t === 'AssignmentExpression' && node.__outer && __own.call(__constNames, node.left.name)) {
    return __call('__lredeclared', [__lit(node.left.name)]);
  }
  if (t === 'ContinueStatement' && node.__toBreak) return { type: 'BreakStatement', label: null };
  // The legacy engine ignores "use strict".
  if (t === 'ExpressionStatement' && node.directive === 'use strict') return { type: 'EmptyStatement' };
  if (t === 'Literal' && typeof node.value === 'string' && /\\u\{/.test(node.raw)) return __lit(__legacyString(node.raw));
  if (t === 'BinaryExpression' && __OPS[node.operator]) {
    node.left = __lreOperand(node.left);
    node.right = __lreOperand(node.right);
    return null;
  }
  if (t === 'UnaryExpression' && (node.operator === '-' || node.operator === '+')) {
    node.argument = __lreOperand(node.argument);
    return null;
  }
  if (t === 'CatchClause' && node.param && node.param.type === 'Identifier') {
    node.body.body.unshift(__stmt({ type: 'AssignmentExpression', operator: '=', left: node.param,
      right: __call('__lcaught', [node.param]) }));
    return null;
  }
  if (t === 'MemberExpression' && !node.__keep) return __call('__lget', [node.object, __key(node)]);
  if (t === 'UnaryExpression' && node.operator === 'typeof') {
    var a = node.argument;
    if (a.type === 'Identifier') return __call('__ltypeofId', [__thunk(a)]);
    if (a.type === 'MemberExpression') return __call('__ltypeofMember', [a.object, __key(a)]);
    return __call('__ltypeof', [a]);
  }
  if (t === 'CallExpression') {
    var c = node.callee;
    if (c.type === 'MemberExpression') {
      return __call('__lcall', [c.object, __key(c), __lit(c.__text)].concat(node.arguments));
    }
    if (c.type === 'Identifier' && c.name !== 'eval') return __call('__lcallId', [__lit(c.name), __thunk(c)].concat(node.arguments));
    if (c.type === 'FunctionExpression') return __call('__lcallSelf', [c].concat(node.arguments));
  }
  if (t === 'NewExpression' && node.callee.type === 'Identifier' && node.callee.name !== 'RegExp') {
    return __call('__lnew', [__lit(node.callee.name), __thunk(node.callee)].concat(node.arguments));
  }
  return null;
}

function __rewriteNode(node) {
  if ((node.type === 'CallExpression' || node.type === 'NewExpression') && node.callee.type === 'Identifier' &&
      node.arguments.length > 0) {
    if (node.callee.name === 'eval' && node.type === 'CallExpression') {
      node.arguments[0] = __spanOf(__call('__checkSrc', [node.arguments[0]]), node.arguments[0]);
    } else if (node.callee.name === 'RegExp') {
      return __call('__makeRe', node.arguments);
    }
  }
  if (__legacy) {
    var legacy = __lrewrite(node);
    if (legacy) return legacy;
  }
  if (node.type === 'BinaryExpression' && __OPS[node.operator]) return __call(__OPS[node.operator], [node.left, node.right]);
  if (node.type === 'UnaryExpression' && node.operator === '-') return __call('__neg', [node.argument]);
  if (node.type === 'UnaryExpression' && node.operator === '+') return __call('__pos', [node.argument]);
  if (node.type === 'AssignmentExpression' && node.operator.length === 2 && __OPS[node.operator[0]]) {
    return { type: 'AssignmentExpression', operator: '=', left: node.left,
             right: __call(__OPS[node.operator[0]], [node.left, node.right]) };
  }
  return node;
}
// ---- the expression's result, made explicit ------------------------------
// The result is the value of the last statement that ran, and the engines
// do not agree with AE (nor with each other) on what a statement that
// yields nothing leaves behind. Every top-level expression statement
// stores into `__cv` instead. AE's JavaScript engine then resets it before
// an `if`, a loop, a `switch` or a `try`, and takes a trailing function
// declaration as the result. Its legacy engine resets it after a `var`.
function __stmt(expression) { return { type: 'ExpressionStatement', expression: expression }; }
function __setCv(value) {
  return __stmt({ type: 'AssignmentExpression', operator: '=', left: { type: 'Identifier', name: '__cv' }, right: value });
}
function __resetCv() { return __setCv({ type: 'UnaryExpression', operator: 'void', prefix: true, argument: { type: 'Literal', value: 0, raw: '0' } }); }
var __RESETS = { IfStatement: 1, WhileStatement: 1, DoWhileStatement: 1, ForStatement: 1, ForInStatement: 1, ForOfStatement: 1, SwitchStatement: 1, TryStatement: 1 };
function __cvOne(stmt, legacy) {
  if (!stmt) return stmt;
  var out = __cvList([stmt], legacy, false);
  return out.length === 1 ? out[0] : __spanOf({ type: 'BlockStatement', body: out }, stmt);
}
function __cvList(list, legacy, top) {
  var out = [];
  for (var i = 0; i < list.length; i++) {
    var s = list[i], t = s.type;
    if (t === 'ExpressionStatement') { out.push(__spanOf(__setCv(s.expression), s)); continue; }
    if (t === 'BlockStatement') s.body = __cvList(s.body, legacy, false);
    else if (t === 'IfStatement') { s.consequent = __cvOne(s.consequent, legacy); s.alternate = __cvOne(s.alternate, legacy); }
    else if (t === 'LabeledStatement' || __LOOPS[t]) s.body = __cvOne(s.body, legacy);
    else if (t === 'TryStatement') {
      s.block.body = __cvList(s.block.body, legacy, false);
      if (s.handler) s.handler.body.body = __cvList(s.handler.body.body, legacy, false);
      if (s.finalizer) s.finalizer.body = __cvList(s.finalizer.body, legacy, false);
    } else if (t === 'SwitchStatement') {
      for (var c = 0; c < s.cases.length; c++) s.cases[c].consequent = __cvList(s.cases[c].consequent, legacy, false);
    }
    if (!legacy && __RESETS[t]) out.push(__resetCv());
    out.push(s);
    if (legacy && t === 'VariableDeclaration') out.push(__resetCv());
    if (!legacy && top && t === 'FunctionDeclaration' && i === list.length - 1) out.push(__setCv({ type: 'Identifier', name: s.id.name }));
  }
  // A trailing function declaration leaves the legacy engine's result as it
  // was, the layer when nothing set it (AE 2026 and 2022, `function f() {}`).
  if (legacy && top && list.length && list[list.length - 1].type === 'FunctionDeclaration') {
    out.unshift(__setCv(__call('__lthis', [])));
  }
  return out;
}

// ---- code output, the source text with the rewritten nodes spliced in -----
// AE's own rewrite keeps the expression's text (a function prints as written,
// with `__add(1, 2)` for `1 + 2`, AE 2026), and so do the line numbers.
var __src = '';
function __isNode(v) { return v !== null && typeof v === 'object' && typeof v.type === 'string'; }
// The spanned children of a node in source order, each with the inserted
// nodes (no span) that go just before it, or after the last one.
function __kids(node) {
  var out = [];
  for (var k in node) {
    if (k === 'type' || k === 'start' || k === 'end' || k === 'loc' || k === '__syn') continue;
    var v = node[k];
    if (Array.isArray(v)) {
      var pending = [], last = null;
      for (var i = 0; i < v.length; i++) {
        if (!__isNode(v[i])) continue;
        if (v[i].start === undefined) { pending.push(v[i]); continue; }
        out.push({ node: v[i], at: v[i].start, pre: pending });
        pending = []; last = v[i];
      }
      if (pending.length) {
        var at = last ? last.end : node.start + (node.type === 'BlockStatement' ? 1 : 0);
        out.push({ node: null, at: at, pre: pending });
      }
    } else if (__isNode(v) && v.start !== undefined) {
      out.push({ node: v, at: v.start, pre: [] });
    }
  }
  out.sort(function (a, b) { return a.at - b.at; });
  return out;
}
function __genSrc(node) {
  var kids = __kids(node), pos = node.start, out = '';
  for (var i = 0; i < kids.length; i++) {
    var kid = kids[i];
    // A shorthand property holds one node as both key and value.
    if (kid.node && kid.at < pos) continue;
    out += __src.slice(pos, kid.at);
    for (var j = 0; j < kid.pre.length; j++) out += kid.node ? __gen(kid.pre[j]) + ' ' : '; ' + __gen(kid.pre[j]);
    if (kid.node) { out += __gen(kid.node); pos = kid.node.end; } else pos = kid.at;
  }
  return out + __src.slice(pos, node.end);
}
function __genSyn(node) {
  switch (node.type) {
    case 'Identifier': return node.name;
    case 'Literal': return node.raw !== undefined ? node.raw : JSON.stringify(node.value);
    case 'CallExpression': return __gen(node.callee) + '(' + node.arguments.map(__genArg).join(', ') + ')';
    case 'UnaryExpression': return node.operator + (/^[a-z]/.test(node.operator) ? ' ' : '') + __gen(node.argument);
    case 'AssignmentExpression': return __gen(node.left) + ' ' + node.operator + ' (' + __gen(node.right) + ')';
    case 'ExpressionStatement': return __gen(node.expression) + ';';
    case 'BlockStatement': return '{ ' + node.body.map(__gen).join(' ') + ' }';
    case 'BreakStatement': return 'break;';
    case 'EmptyStatement': return ';';
    // The thunk the legacy rewrite wraps a name in.
    case 'FunctionExpression': return 'function () {\n  return ' + __gen(node.body.body[0].argument) + ';\n}';
  }
  throw new Error('no printer for ' + node.type);
}
function __gen(node) { return node.start === undefined || node.__syn ? __genSyn(node) : __genSrc(node); }
// In `(a, b) + c` the parentheses are outside the operand's span.
function __genArg(node) { return node.type === 'SequenceExpression' ? '(' + __gen(node) + ')' : __gen(node); }

// The rewritten code and, on the legacy engine, its top-level names.
function __rewrite(src) {
  var key = (__legacy ? 'L:' : 'J:') + src;
  var entry = __cache.get(key);
  if (entry === undefined) {
    try { entry = __compile(src); } catch (e) { entry = { error: e }; }
    // The oldest goes past a few thousand expressions, so memory stays bounded.
    if (__cache.size >= 4096) __cache.delete(__cache.keys().next().value);
    __cache.set(key, entry);
  }
  if (entry.error) throw entry.error;
  return entry;
}
function __compile(src) {
  var ast;
  try {
    ast = __parse(src);
  } catch (e) {
    // The JavaScript engine words a syntax error as V8 does (AE 2026). The
    // source is only compiled, never run.
    if (!__legacy) { try { Function(src); } catch (v8) { if (v8 instanceof SyntaxError) throw v8; } }
    throw e;
  }
  var top = {};
  __src = ast.__src;
  __constNames = {};
  if (__legacy) __lprep(ast, { fn: false, breaks: [], top: top, locals: {} });
  ast.body = __cvList(ast.body, __legacy, true);
  ast = __walk(ast, __rewriteNode);
  var fns = {};
  if (__legacy) __fnTexts(ast, fns);
  return { code: __gen(ast), top: top, fns: fns };
}
// Each function of the rewritten code as written, by the text it runs as.
function __fnTexts(node, out) {
  if (Array.isArray(node)) {
    for (var i = 0; i < node.length; i++) __fnTexts(node[i], out);
    return;
  }
  if (!__isNode(node)) return;
  if ((node.type === 'FunctionExpression' || node.type === 'FunctionDeclaration') && node.start !== undefined && !node.__syn) {
    out[__gen(node)] = __src.slice(node.start, node.end).split(__CONST_MARK).join('const');
  }
  for (var k in node) {
    var v = node[k];
    if (Array.isArray(v) || __isNode(v)) __fnTexts(v, out);
  }
}
// The types of the first `max` tokens of `src`, as far as acorn reads them.
function __tokenTypes(src, max) {
  var out = [];
  try {
    var tokens = acorn.tokenizer(src, { ecmaVersion: __level() });
    for (var t = tokens.getToken(); t.type !== acorn.tokTypes.eof && out.length < max; t = tokens.getToken()) {
      out.push(t.type);
    }
  } catch (e) {
    // The tokens before one acorn cannot read.
  }
  return out;
}
function __mendable(src, pos) {
  var T = acorn.tokTypes, at = __tokenTypes(src.slice(pos), 1)[0];
  if (at === T._else) return true;
  if (at !== undefined && at !== T._while) return false;
  var before = __tokenTypes(src.slice(0, pos), Infinity);
  if (at === undefined) return before[before.length - 1] === T._else;
  return before.indexOf(T._do) >= 0;
}
// The legacy engine takes a statement ended by `else` or by a do-while's
// `while` without a semicolon, as `if (c) a else b`, and an `else` ending
// the source (AE 2026).
function __parse(src) {
  var at = -1;
  for (;;) {
    if (__legacy) src = __constAsVar(src);
    try {
      var ast = acorn.parse(src, { ecmaVersion: __level(), allowReturnOutsideFunction: true });
      ast.__src = src;
      return ast;
    } catch (e) {
      if (__legacy && /^Invalid regular expression: .*: Invalid group/.test(e.message)) {
        src = __neverMatch(src, e.pos);
        continue;
      }
      // The legacy engine takes a function statement without a name (AE 2026
      // and 2022, `function () {}` gives the layer).
      if (__legacy && src[e.pos] === '(' && /(^|[\s;{}])function\s*$/.test(src.slice(0, e.pos))) {
        src = src.slice(0, e.pos) + ' __anonymous' + src.slice(e.pos);
        continue;
      }
      // A semicolon does not mend an `else` without an `if`.
      if (!__legacy || e.pos === at + 1 || !__mendable(src, e.pos)) throw e;
      at = e.pos;
      src = src.slice(0, at) + ';' + src.slice(at);
    }
  }
}

// Names the realm holds before any expression runs. Whatever an expression
// adds, as `x = 5` without `var`, is removed after it, so nothing leaks into
// the next evaluation.
var __baseline = null;
var __global = (function () { return this; })();
// AE's global holds these host names (AE 2026), so `this.thisLayer` in a
// plain function finds them. A `for in` over it lists thisLayer and
// thisProperty only.
['thisComp', 'thisLayer', 'thisProperty', 'effect', 'value'].forEach(function (n) {
  var listed = n === 'thisLayer' || n === 'thisProperty';
  Object.defineProperty(__global, n, { get: function () { return __scope[n]; }, enumerable: listed, configurable: true });
});
// The globals the expressions added, deleted and returned with their
// descriptors. An expression evaluated inside another neither sees nor
// changes the other's (AE 2026), and none outlives its evaluation.
function __takeAdded() {
  var names = Object.getOwnPropertyNames(__global), aside = [], i, name;
  for (i = 0; i < names.length; i++) {
    if (__own.call(__baseline, names[i])) continue;
    aside.push([names[i], Object.getOwnPropertyDescriptor(__global, names[i])]);
    try { delete __global[names[i]]; } catch (e) {}
  }
  // A built-in an expression changed or deleted, as `Math = 5`, is set back
  // too. The glue's own `__` names change on purpose.
  for (name in __baseline) {
    if (name.charCodeAt(0) === 95 && name.charCodeAt(1) === 95) continue;
    var base = __baseline[name], now = Object.getOwnPropertyDescriptor(__global, name);
    if (now !== undefined && now.value === base.value && now.get === base.get) continue;
    aside.push([name, now]);
    Object.defineProperty(__global, name, base);
  }
  return aside;
}
function __putBack(aside) {
  for (var i = 0; i < aside.length; i++) {
    if (aside[i][1] === undefined) delete __global[aside[i][0]];
    else Object.defineProperty(__global, aside[i][0], aside[i][1]);
  }
}

// A legacy Source Text result. A number or an array prints as the legacy
// engine prints them, a property with a plain value as that value, and any
// other object goes to the host, which names it (AE 2026).
function __ltext(r) {
  if (__isProxy(r)) {
    var v = __val(r);
    if (v === r || (typeof v !== 'number' && typeof v !== 'string' && typeof v !== 'boolean')) return r;
    r = v;
  }
  return typeof r === 'number' || typeof r === 'function' || Array.isArray(r) || __plainObject(r) ? __lstr(r) : r;
}
// An object a script made, which prints with its own toString, as `$`'s
// "[Helper Object]" (AE 2026).
function __plainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v) && !__isProxy(v);
}

// `text` is true for a Source Text, whose result the legacy engine
// names rather than reads when it is a property ("[object Property]").
function __evaluate(src, legacy, text) {
  if (__baseline === null) {
    __baseline = {};
    var names = Object.getOwnPropertyNames(__global);
    for (var i = 0; i < names.length; i++) __baseline[names[i]] = Object.getOwnPropertyDescriptor(__global, names[i]);
  }
  // One expression can evaluate another (a property that carries one).
  var saved = [__legacy, __has, __local, __added, __topNames, __proxies, __noValue, __hostObjects, __textEval,
    __constsRun, __fnSources];
  var aside = __takeAdded();
  __legacy = legacy === true;
  __textEval = text === true;
  __constsRun = {};
  __has = Object.create(__HOST_NAMES);
  // The host holds no `eval`, which runs the expression below.
  __has.eval = false;
  __local = {};
  __added = {};
  __proxies = {};
  __noValue = {};
  __hostObjects = {};
  try {
    // Only `__` names here. The scope answers for every other one.
    var __entry = __rewrite(src);
    // A copy, as `eval` adds the names its code declares.
    __topNames = Object.assign({}, __entry.top);
    __fnSources = __entry.fns;
    var __cv;
    with (__scope) {
      eval(__entry.code);
    }
    // A property result is read in Python, a text property on a numeric
    // property refused by its class.
    if (__legacy && text) return __encode(__ltext(__cv));
    return __encode(text && __plainObject(__cv) ? String(__cv) : __cv);
  } finally {
    __legacy = saved[0]; __has = saved[1]; __local = saved[2]; __added = saved[3];
    __topNames = saved[4]; __proxies = saved[5]; __noValue = saved[6]; __hostObjects = saved[7];
    __textEval = saved[8]; __constsRun = saved[9]; __fnSources = saved[10];
    __takeAdded();
    __putBack(aside);
  }
}

// ---- AE's host classes and `$` (AE 2026 and 2022) -------------------------
// On the JavaScript engine each class is a global function no script can
// call or construct, named "" and printed as native code. Its prototype
// lists the class's members in AE's order and extends its parent's, and a
// host object's prototype is its class's. The legacy engine's classes are
// named functions that return undefined and cannot be constructed, without
// a chain, and it has no Custom or TextStyleProperty.
var __CLASSES = {}, __LCLASSES = {};
var __NO_CREATE = 'The ::create static method has not been implemented for this class.';
var __LEGACY_LESS = __set(['Custom', 'TextStyleProperty']);
function __makeClasses(classes) {
  var helper = Object.create(__helperProto());
  Object.defineProperty(helper, 'global', { value: __global, writable: true, enumerable: true, configurable: true });
  for (var name in classes) {
    var c = classes[name];
    var proto = Object.create(c.parent ? __CLASSES[c.parent].prototype : Object.prototype);
    var target = function () { throw new Error(__NO_CREATE); };
    Object.defineProperty(target, 'name', { value: '' });
    target.prototype = proto;
    var cls = new Proxy(target, {});
    for (var i = 0; i < c.members.length; i++) {
      var m = c.members[i];
      Object.defineProperty(proto, m, { value: m === 'constructor' ? cls : undefined, writable: true, configurable: true });
    }
    __CLASSES[name] = cls;
    Object.defineProperty(__global, name, { value: cls });
    helper[name] = cls;
    if (!__own.call(__LEGACY_LESS, name)) __LGLOBALS[name] = __legacyClass(name);
  }
  Object.defineProperty(__global, '$', { value: helper });
  __LGLOBALS.$ = __legacyHelper();
}
function __helperProto() {
  var ctor = function () {};
  Object.defineProperty(ctor, 'name', { value: '' });
  var proto = { log: function () {}, evalFile: function () {}, toString: function () { return '[Helper Object]'; } };
  Object.defineProperty(proto, 'constructor', { value: ctor, writable: true, configurable: true });
  Object.defineProperty(proto, 'engineName', { value: 'torq/napi' });
  return proto;
}
function __legacyClass(name) {
  var f = function () {};
  Object.defineProperty(f, 'name', { value: name });
  f.toString = function () { return '\rfunction ' + name + '() {\r    [native code]\r}\r'; };
  __LCLASSES[name] = f;
  return f;
}
// The legacy engine's `$`, ExtendScript's, with the members whose value AE
// shows on every machine.
function __legacyHelper() {
  var helper = {
    version: '4.5.6', build: '80.1060872', global: __global, level: 0, fileName: '', line: 1,
    hiresTimer: 0, engineName: ''
  };
  var fns = { evalFile: 1, write: 1, writeln: 1, sleep: 1 };
  for (var k in fns) Object.defineProperty(helper, k, { value: function () {} });
  Object.defineProperty(helper, 'toString', { value: function () { return '[Helper Object]'; } });
  return helper;
}
// The class of a host object, its type name.
function __classOf(type) {
  var classes = __legacy ? __LCLASSES : __CLASSES;
  return __own.call(classes, type) ? classes[type] : null;
}

// What node_host.js reaches, the one name the realm's own scripts can see
// and `Object.getOwnPropertyNames(globalThis)` does not list.
var __glue = {
  install: function (py, ecma, names, classes) {
    __py_get = py.get; __py_call = py.call; __py_text = py.text;
    __py_scope_get = py.scopeGet; __py_scope_has = py.scopeHas;
    __ecmaVersion = ecma;
    for (var i = 0; i < names.length; i++) __HOST_NAMES[names[i]] = true;
    __makeClasses(classes);
  },
  // The evaluation node_host.js runs next, `src`, `legacy` and `text`.
  args: null,
  run: function () { return __evaluate(__glue.args.src, __glue.args.legacy, __glue.args.text); }
};
