// The outside of the building: walls, windows, roof, entrance and garden,
// drawn around whatever floors and rooms the property has. room-scene.js shows
// it and cuts it open. Everything of one material is one mesh, so the whole
// exterior costs about twenty draws.
//
//   const shell = BuildingShell.make(floors, 'Property name');
//   shell.dress(floors)   lights windows: room.share (0 to 1) of a room's windows
//   shell.setCut(y)       leaves out everything above y
//   shell.focus(i)        lays the floor of storey i, for looking in from above
//   shell.slice()         floor and low outer walls of one storey, for the opened building
//   shell.hover(i)        shows which storey the pointer is on
(function () {
  'use strict';
  const H = 3; // one storey, in metres
  const CUT = 1.05; // walls left standing when looking into a storey
  const GROUND = -0.45;

  function texture(w, h, draw, repeat) {
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    draw(canvas.getContext('2d'), w, h);
    const map = new THREE.CanvasTexture(canvas);
    map.colorSpace = THREE.SRGBColorSpace;
    map.anisotropy = 4;
    if (repeat) map.wrapS = map.wrapT = THREE.RepeatWrapping;
    return map;
  }
  function random(seed) {
    return function () { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  }
  function speckle(base, light, dark, count) {
    return function (c, w, h) {
      const next = random(7);
      c.fillStyle = base;
      c.fillRect(0, 0, w, h);
      for (let i = 0; i < count; i += 1) {
        c.fillStyle = next() > 0.5 ? light : dark;
        c.fillRect(next() * w, next() * h, 1 + next() * 2, 1 + next() * 2);
      }
    };
  }
  function tiles(base, joint, columns, rows, shift) {
    return function (c, w, h) {
      const next = random(11);
      c.fillStyle = joint;
      c.fillRect(0, 0, w, h);
      for (let y = 0; y < rows; y += 1) {
        for (let x = -1; x <= columns; x += 1) {
          const shade = Math.round((next() - 0.5) * 18);
          c.fillStyle = 'rgb(' + base.map(function (v) { return v + shade; }).join() + ')';
          c.fillRect((x + (shift && y % 2 ? 0.5 : 0)) * w / columns + 1, y * h / rows + 1, w / columns - 2, h / rows - 2);
        }
      }
    };
  }
  function litWindow(c, w, h) { // a warm room behind half-drawn curtains
    const glow = c.createLinearGradient(0, 0, 0, h);
    glow.addColorStop(0, '#fff0bd');
    glow.addColorStop(1, '#ffc45c');
    c.fillStyle = glow;
    c.fillRect(0, 0, w, h);
    [[0, 0.24], [0.76, 1]].forEach(function (span) {
      for (let x = span[0] * w; x < span[1] * w; x += 4) {
        c.fillStyle = Math.round(x / 4) % 2 ? '#eda04a' : '#f8b75f';
        c.fillRect(x, 0, 4, h);
      }
    });
  }
  function sign(name) {
    return function (c, w, h) {
      c.fillStyle = '#10145f';
      c.fillRect(0, 0, w, h);
      c.fillStyle = '#e8a33d';
      c.fillRect(0, h - 10, w, 10);
      c.fillStyle = '#ffffff';
      c.textAlign = 'center';
      c.textBaseline = 'middle';
      let size = 74;
      do { c.font = '800 ' + size + 'px system-ui, sans-serif'; size -= 4; } while (c.measureText(name).width > w - 50 && size > 20);
      c.fillText(name, w / 2, h / 2 - 3, w - 40);
    };
  }

  function box(w, h, d, x, y, z, scale) { // textures keep their real size when scale is given
    const geometry = new THREE.BoxGeometry(w, h, d);
    if (scale) {
      const p = geometry.attributes.position;
      const n = geometry.attributes.normal;
      const uv = geometry.attributes.uv;
      for (let i = 0; i < p.count; i += 1) {
        if (Math.abs(n.getY(i)) > 0.5) uv.setXY(i, (p.getX(i) + x) / scale, (p.getZ(i) + z) / scale);
        else uv.setXY(i, (Math.abs(n.getX(i)) > 0.5 ? p.getZ(i) + z : p.getX(i) + x) / scale, (p.getY(i) + y) / scale);
      }
    }
    return geometry.translate(x, y, z);
  }

  function make(floors, name) {
    const rooms = floors.reduce(function (all, floor) { return all.concat(floor.rooms); }, []);
    const count = floors.length;
    const x0 = Math.min.apply(null, rooms.map(function (r) { return r.x; })) - 0.45;
    const z0 = Math.min.apply(null, rooms.map(function (r) { return r.y; })) - 0.45;
    const x1 = Math.max.apply(null, rooms.map(function (r) { return r.x + r.w; })) + 0.45;
    const z1 = Math.max.apply(null, rooms.map(function (r) { return r.y + r.h; })) + 1.9; // a corridor along the front
    const W = x1 - x0;
    const D = z1 - z0;
    const cx = (x0 + x1) / 2;
    const cz = (z0 + z1) / 2;
    const top = count * H;
    const plot = [x0 - 3.4, z0 - 2.8, x1 + 3.4, z1 + 4.6];
    const plane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 1000);
    const group = new THREE.Group();

    function standard(options, cut) {
      const material = new THREE.MeshStandardMaterial(Object.assign({ roughness: 0.9 }, options));
      if (cut) { material.clippingPlanes = [plane]; material.clipShadows = true; }
      return material;
    }
    const lit = new THREE.MeshBasicMaterial({ map: texture(64, 80, litWindow), clippingPlanes: [plane] });
    const materials = {
      plaster: standard({ map: texture(256, 256, speckle('#f1e8d8', '#f7f0e3', '#e8dcc8', 2600), true) }, true),
      stone: standard({ map: texture(256, 256, tiles([190, 170, 143], '#94836b', 4, 8, true), true) }, true),
      white: standard({ color: '#fbfaf6', roughness: 0.7 }, true),
      navy: standard({ color: '#1b2080', roughness: 0.55 }, true),
      frame: standard({ color: '#3b434e', roughness: 0.5, metalness: 0.3 }, true),
      glass: standard({ color: '#3d5673', roughness: 0.12, metalness: 0.75, envMapIntensity: 2.4 }, true),
      roof: standard({ map: texture(128, 128, tiles([201, 196, 186], '#aba596', 4, 4), true) }, true),
      tank: standard({ color: '#22262c', roughness: 0.5 }, true),
      solar: standard({ map: texture(128, 128, tiles([28, 46, 102], '#8fa1c4', 6, 4)), roughness: 0.25, metalness: 0.4 }, true),
      sign: standard({ map: texture(1024, 160, sign(name)), roughness: 0.6 }, true),
      lit: lit,
      base: standard({ map: texture(256, 256, tiles([176, 168, 156], '#8d867a', 3, 3), true) }),
      paving: standard({ map: texture(256, 256, tiles([205, 192, 172], '#ab9d87', 4, 8, true), true) }),
      grass: standard({ map: texture(256, 256, speckle('#86ad62', '#97bd71', '#76a055', 5200), true), roughness: 1 }),
      wall: standard({ color: '#efe7d8' }),
      leaf: standard({ color: '#5f9450' }),
      leafDark: standard({ color: '#467a43' }),
      trunk: standard({ color: '#7d5b40' }),
      deck: standard({ map: texture(256, 256, tiles([222, 214, 200], '#c2b8a6', 4, 4), true), roughness: 0.7 }),
      rim: standard({ color: '#ffffff', roughness: 0.8 }),
    };
    const parts = {};
    function add(material) {
      parts[material] = (parts[material] || []).concat(Array.prototype.slice.call(arguments, 1));
    }
    function mesh(list, material, parent) {
      const node = new THREE.Mesh(list.length === 1 ? list[0] : THREE.mergeGeometries(list), materials[material]);
      if (list.length > 1) list.forEach(function (g) { g.dispose(); });
      node.castShadow = material !== 'lit' && material !== 'grass';
      node.receiveShadow = material !== 'lit';
      (parent || group).add(node);
      return node;
    }
    // Things on a wall are made facing the viewer, then moved to their side.
    const SIDES = {
      front: { length: W, turn: 0, at: function (s) { return [x0 + s, z1]; }, room: function (r) { return r.y + r.h; } },
      right: { length: D, turn: Math.PI / 2, at: function (s) { return [x1, z0 + s]; }, room: function (r) { return r.x + r.w; } },
      back: { length: W, turn: Math.PI, at: function (s) { return [x0 + s, z0]; }, room: function (r) { return -r.y; } },
      left: { length: D, turn: -Math.PI / 2, at: function (s) { return [x0, z0 + s]; }, room: function (r) { return -r.x; } },
    };
    function place(geometry, side, s, y) {
      const p = SIDES[side].at(s);
      return geometry.rotateY(SIDES[side].turn).translate(p[0], y, p[1]);
    }

    /* ── Walls, floor edges and roof ── */
    const T = 0.2;
    function ring(low, high, out, thick, scale) { // four walls, `out` beyond the face of the building
      const y = (low + high) / 2;
      const h = high - low;
      return [
        box(W + out * 2, h, thick, cx, y, z1 + out - thick / 2, scale), box(W + out * 2, h, thick, cx, y, z0 - out + thick / 2, scale),
        box(thick, h, D + (out - thick) * 2, x1 + out - thick / 2, y, cz, scale), box(thick, h, D + (out - thick) * 2, x0 - out + thick / 2, y, cz, scale),
      ];
    }
    add.apply(null, ['stone'].concat(ring(-0.05, H - 0.2, 0, T, 1.6)));
    if (count > 1) add.apply(null, ['plaster'].concat(ring(H - 0.2, top, 0, T, 3)));
    for (let i = 1; i <= count; i += 1) add('white', box(W + 0.24, 0.18, D + 0.24, cx, i * H - 0.11, cz));
    add.apply(null, ['plaster'].concat(ring(top - 0.02, top + 0.75, 0, T, 3)));
    add.apply(null, ['white'].concat(ring(top + 0.75, top + 0.85, 0.06, T + 0.12)));
    add('roof', box(W - 0.2, 0.06, D - 0.2, cx, top + 0.01, cz, 2.4));

    /* ── Entrance, under a tower with the stairs behind it ── */
    const door = Math.max(1.9, Math.min(W - 1.9, W > 9 ? W * 0.36 : W / 2)); // along the front
    const ex = x0 + door;
    const towerTop = top + 1.5;
    add('navy', box(2.5, towerTop, 0.5, ex, towerTop / 2, z1 + 0.02));
    add('white', box(2.66, 0.1, 0.66, ex, towerTop + 0.05, z1 + 0.02));
    if (count > 1) {
      const tall = top - H - 0.3;
      add('glass', box(1.1, tall, 0.04, ex, H + 0.35 + tall / 2, z1 + 0.28));
      add('frame', box(0.06, tall, 0.1, ex - 0.55, H + 0.35 + tall / 2, z1 + 0.29), box(0.06, tall, 0.1, ex + 0.55, H + 0.35 + tall / 2, z1 + 0.29));
      for (let y = H + 0.35; y <= H + 0.36 + tall; y += tall / Math.max(1, Math.round(tall / 1.1))) add('frame', box(1.16, 0.06, 0.1, ex, y, z1 + 0.29));
    }
    add('glass', box(1.7, 2.15, 0.04, ex, 1.08, z1 + 0.28));
    [-0.85, 0, 0.85].forEach(function (x) { add('frame', box(0.07, 2.2, 0.1, ex + x, 1.1, z1 + 0.29)); });
    add('frame', box(1.77, 0.08, 0.1, ex, 2.2, z1 + 0.29));
    add('white', box(0.04, 0.6, 0.05, ex - 0.12, 1.05, z1 + 0.37), box(0.04, 0.6, 0.05, ex + 0.12, 1.05, z1 + 0.37));
    const signWidth = Math.min(5.2, W - 0.8);
    const signX = Math.max(x0 + 0.4 + signWidth / 2, Math.min(x1 - 0.4 - signWidth / 2, ex));
    add('white', box(Math.max(3.4, signWidth), 0.16, 1.7, signX, 2.5, z1 + 1.05));
    [-1, 1].forEach(function (side) {
      add('white', box(0.13, 2.5, 0.13, signX + side * (Math.max(3.4, signWidth) / 2 - 0.2), 1.2, z1 + 1.72));
    });
    const board = mesh([new THREE.PlaneGeometry(signWidth, signWidth * 0.156)], 'sign');
    board.position.set(signX, 2.62 + signWidth * 0.078, z1 + 1.8);
    add('navy', box(signWidth, signWidth * 0.156, 0.1, signX, 2.62 + signWidth * 0.078, z1 + 1.74));

    /* ── On the roof ── */
    const sx = x1 - Math.min(2.2, W * 0.25);
    add('plaster', box(2.2, 2, 2, sx, top + 1, z0 + 1.6, 3));
    add('white', box(2.5, 0.14, 2.3, sx, top + 2.07, z0 + 1.6));
    add('frame', box(0.85, 1.7, 0.05, sx, top + 0.87, z0 + 2.62));
    if (W > 6) {
      const tx = sx - 2.4;
      add('frame', box(1.3, 0.5, 1.3, tx, top + 0.28, z0 + 1.4));
      add('tank', new THREE.CylinderGeometry(0.62, 0.66, 1.15, 24).translate(tx, top + 1.1, z0 + 1.4),
        new THREE.CylinderGeometry(0.26, 0.6, 0.18, 24).translate(tx, top + 1.76, z0 + 1.4));
      [0.8, 1.15, 1.5].forEach(function (y) { add('tank', new THREE.CylinderGeometry(0.69, 0.69, 0.06, 24).translate(tx, top + y, z0 + 1.4)); });
      for (let x = x0 + 1.4; x < tx - 1.9 && x < x0 + 7; x += 1.9) {
        add('solar', new THREE.BoxGeometry(1.7, 0.05, 1.1).rotateX(0.42).translate(x, top + 0.62, z0 + 1.5));
        add('frame', box(0.06, 0.8, 0.06, x - 0.6, top + 0.4, z0 + 1.1), box(0.06, 0.8, 0.06, x + 0.6, top + 0.4, z0 + 1.1));
      }
    }

    /* ── Windows. Each one belongs to the room behind it. ── */
    const windows = [];
    Object.keys(SIDES).forEach(function (side) {
      const wall = SIDES[side];
      const bays = Math.max(1, Math.floor((wall.length - 0.5) / 1.75));
      for (let level = 0; level < count; level += 1) {
        for (let bay = 0; bay < bays; bay += 1) {
          const s = (bay + 0.5) * wall.length / bays;
          if (side === 'front' && Math.abs(s - door) < 1.9) continue;
          const y = level * H + 1.62;
          const balcony = side === 'front' && level > 0 && bay % 2 === 0;
          const w = 1.02;
          const h = balcony ? 2 : 1.25;
          const mid = balcony ? y - 0.38 : y;
          add('frame', place(box(w + 0.1, 0.07, 0.12, 0, h / 2, 0.03), side, s, mid), place(box(w + 0.1, 0.07, 0.12, 0, -h / 2, 0.03), side, s, mid),
            place(box(0.07, h, 0.12, -w / 2, 0, 0.03), side, s, mid), place(box(0.07, h, 0.12, w / 2, 0, 0.03), side, s, mid), place(box(0.04, h, 0.07, 0, 0, 0.03), side, s, mid));
          add('white', place(box(w + 0.44, 0.09, 0.42, 0, 0, 0.2), side, s, level * H + 2.36));
          if (!balcony) add('white', place(box(w + 0.26, 0.07, 0.2, 0, 0, 0.09), side, s, y - 0.68));
          else {
            add('white', place(box(1.6, 0.12, 0.85, 0, 0, 0.42), side, s, level * H + 0.05));
            const rail = [box(1.56, 0.05, 0.05, 0, 0.98, 0.8), box(0.05, 0.05, 0.8, -0.76, 0.98, 0.42), box(0.05, 0.05, 0.8, 0.76, 0.98, 0.42)];
            for (let n = 0; n <= 8; n += 1) rail.push(box(0.03, 0.9, 0.03, -0.76 + n * 0.19, 0.54, 0.8));
            [0.2, 0.5].forEach(function (z) { rail.push(box(0.03, 0.9, 0.03, -0.76, 0.54, z), box(0.03, 0.9, 0.03, 0.76, 0.54, z)); });
            rail.forEach(function (bar) { add('frame', place(bar, side, s, level * H)); });
          }
          const p = wall.at(s);
          const behind = floors[level].rooms.filter(function (r) {
            return side === 'front' || side === 'back' ? r.x <= p[0] && p[0] <= r.x + r.w : r.y <= p[1] && p[1] <= r.y + r.h;
          }).sort(function (a, b) { return wall.room(b) - wall.room(a); })[0];
          windows.push({ side: side, s: s, y: mid, w: w, h: h, room: behind ? behind.id : null });
        }
      }
    });

    /* ── Garden ── */
    const pw = plot[2] - plot[0];
    const pd = plot[3] - plot[1];
    const px = (plot[0] + plot[2]) / 2;
    const pz = (plot[1] + plot[3]) / 2;
    const G = GROUND;
    add('base', box(W + 0.5, G * -1 - 0.03, D + 0.5, cx, G / 2 - 0.015, cz, 1.8), box(3, 0.3, 0.8, ex, G + 0.15, z1 + 0.6, 1.8), box(3, 0.15, 1.2, ex, G + 0.075, z1 + 0.8, 1.8));
    add('grass', box(pw, 0.4, pd, px, G - 0.2, pz, 4));
    add('paving', box(2, 0.05, plot[3] - z1 - 0.2, ex, G + 0.02, (plot[3] + z1) / 2, 2), box(W + 1.6, 0.04, 1.5, cx, G + 0.015, z1 + 0.95, 2));
    const fence = [[plot[0], ex - 1.5], [ex + 1.5, plot[2]]];
    fence.forEach(function (span) {
      const length = span[1] - span[0];
      if (length > 0.2) add('wall', box(length, 0.65, 0.16, (span[0] + span[1]) / 2, G + 0.33, plot[3] - 0.1));
    });
    add('wall', box(pw, 0.65, 0.16, px, G + 0.33, plot[1] + 0.1), box(0.16, 0.65, pd, plot[0] + 0.1, G + 0.33, pz), box(0.16, 0.65, pd, plot[2] - 0.1, G + 0.33, pz),
      box(0.36, 1.25, 0.36, ex - 1.5, G + 0.62, plot[3] - 0.1), box(0.36, 1.25, 0.36, ex + 1.5, G + 0.62, plot[3] - 0.1));
    const next = random(23);
    function bush(x, z, size, material) {
      add(material, new THREE.SphereGeometry(size, 12, 9).scale(1, 0.8, 1).translate(x, G + size * 0.55, z));
    }
    function tree(x, z, size) {
      add('trunk', new THREE.CylinderGeometry(0.07 * size, 0.12 * size, 1.5 * size, 8).translate(x, G + 0.75 * size, z));
      [[0, 1.95, 0, 0.8], [0.48, 1.6, 0.2, 0.56], [-0.45, 1.65, -0.15, 0.6], [0.05, 1.55, 0.5, 0.52], [0.1, 1.7, -0.5, 0.55]].forEach(function (b, i) {
        add(i % 2 ? 'leafDark' : 'leaf', new THREE.SphereGeometry(b[3] * size, 12, 9).translate(x + b[0] * size, G + b[1] * size, z + b[2] * size));
      });
    }
    [[plot[0] + 1.5, z0 - 0.6, 1.5], [plot[2] - 1.4, z0 - 0.4, 1.6], [plot[0] + 1.4, z1 - 1, 1.2], [cx, plot[1] + 1.2, 1.4], [plot[2] - 1.3, z1 + 1.4, 1.05]].forEach(function (t) { tree(t[0], t[1], t[2]); });
    for (let x = x0 + 0.6; x < x1 - 0.3; x += 0.95) if (Math.abs(x - ex) > 2) bush(x, z1 + 2.05 + next() * 0.12, 0.3 + next() * 0.1, next() > 0.5 ? 'leaf' : 'leafDark');
    for (let z = z0 + 0.8; z < z1 - 0.4; z += 1.3) bush(x1 + 0.75, z, 0.3 + next() * 0.12, next() > 0.5 ? 'leaf' : 'leafDark');

    Object.keys(parts).forEach(function (material) { mesh(parts[material], material); });

    /* ── What changes ── */
    let glassNodes = [];
    let shown = '';
    function dress(list) {
      const share = {};
      list.forEach(function (floor) { floor.rooms.forEach(function (room) { share[room.id] = room.share || 0; }); });
      const groups = {};
      windows.forEach(function (item, index) { if (item.room !== null) (groups[item.room] = groups[item.room] || []).push(index); });
      const on = [];
      Object.keys(groups).forEach(function (id) {
        const own = groups[id];
        const wanted = share[id] ? Math.max(1, Math.round(share[id] * own.length)) : 0;
        for (let i = 0; i < wanted; i += 1) on.push(own[Math.floor(i * own.length / wanted)]);
      });
      const key = on.join();
      if (glassNodes.length && key === shown) return;
      shown = key;
      glassNodes.forEach(function (node) { group.remove(node); node.geometry.dispose(); });
      glassNodes = [['lit', true], ['glass', false]].map(function (kind) {
        const panes = windows.filter(function (_item, index) { return (on.indexOf(index) !== -1) === kind[1]; }).map(function (item) {
          return place(new THREE.PlaneGeometry(item.w, item.h).translate(0, 0, 0.025), item.side, item.s, item.y);
        });
        return panes.length ? mesh(panes, kind[0]) : null;
      }).filter(Boolean);
    }

    const deck = mesh([box(W - 0.3, 0.02, D - 0.3, cx, -0.02, cz, 2)], 'deck');
    const rim = mesh(ring(CUT - 0.02, CUT + 0.05, 0.02, T + 0.04), 'rim');
    deck.visible = rim.visible = false;
    deck.castShadow = rim.castShadow = false;
    let cuttings = null;
    function slice() {
      const part = new THREE.Group();
      cuttings = cuttings || [
        ['deck', [box(W, 0.2, D, cx, -0.12, cz, 2)]], ['wall', ring(-0.2, 0.7, 0, T)],
        ['rim', ring(0.7, 0.76, 0.02, T + 0.04).concat(ring(-0.24, -0.06, 0.08, T))],
      ].map(function (kind) { return [kind[0], THREE.mergeGeometries(kind[1])]; });
      cuttings.forEach(function (kind) { mesh([kind[1]], kind[0], part); });
      return part;
    }
    const glow = new THREE.Mesh(new THREE.BoxGeometry(W + 0.5, H - 0.1, D + 0.5), new THREE.MeshBasicMaterial({ color: '#ffb73d', transparent: true, opacity: 0.2, depthWrite: false }));
    glow.visible = false;
    group.add(glow);
    const picks = floors.map(function (floor, i) {
      const pick = new THREE.Mesh(new THREE.BoxGeometry(W + 0.4, i === count - 1 ? H + 1 : H, D + 0.4), lit);
      pick.position.set(cx, i * H + H / 2 + (i === count - 1 ? 0.5 : 0), cz);
      pick.visible = false;
      pick.userData.floor = i;
      group.add(pick);
      return pick;
    });

    return {
      group: group, height: H, cutAbove: CUT, foot: [x0, z0, x1, z1], top: top + 2.4, picks: picks, dress: dress, slice: slice,
      setCut: function (y) { plane.constant = y; },
      focus: function (i, open) {
        deck.visible = i !== null;
        rim.visible = i !== null && open;
        if (i !== null) deck.position.y = rim.position.y = i * H;
      },
      hover: function (i) {
        glow.visible = i !== null;
        if (i !== null) glow.position.set(cx, i * H + H / 2 - 0.05, cz);
      },
      dispose: function () {
        group.traverse(function (node) { if (node.geometry) node.geometry.dispose(); });
        glow.material.dispose();
        Object.keys(materials).forEach(function (key) { if (materials[key].map) materials[key].map.dispose(); materials[key].dispose(); });
      },
    };
  }

  window.BuildingShell = { make: make };
}());
