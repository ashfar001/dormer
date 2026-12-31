// The 3D building: floors stacked above each other, rooms without a roof, and
// furnished rooms with single and double-decker beds. Uses three.js
// (vendor/three.room.min.js, loaded first by whoever needs this).
//
//   const scene = RoomScene.create(hostElement, { onRoom(id) {}, onBed(id) {} });
//   scene.update({ floors, floor: 0 | null, room: id | null, selected: [ids] });
//
// Extras used by the dashboard: `marked: [ids]` makes those beds glow and fades
// the names of rooms without one; `note` on a room or floor replaces the small
// text under its name. handlers.shell(floors) gives the building its outside
// (building-shell.js): it stands closed until `open: true` spreads the floors
// apart, `floor` takes off everything above that floor, or `room` goes inside.
// handlers.onFloor(index) says a floor of the closed building was touched.
// Rooms and beds are only built once somebody looks inside.
//
// `floors` is what properties/map_views.py map_data returns. floor null shows
// every floor; a room id shows that room alone. One floor-grid cell is 1 m.
// Nothing is drawn unless something changes, to spare phone batteries.
(function () {
  'use strict';

  const DUVET = { free: '#4f9a7c', selected: '#1c2199', occupied: '#7f8896', booked: '#5478b8', held: '#5478b8', locked: '#8a6bb0', unavailable: '#a3a9b3' };
  const MARKS = { selected: '✓ ', occupied: '✕ ', booked: '◷ ', held: '◷ ', cleaning: '≈ ', maintenance: '⊘ ', blocked: '⊘ ', locked: '🔒 ' };
  const WALL = { overview: 1.05, tall: 2.6, near: 0.1 };
  const DECK = { single: 0.34, lower: 0.34, upper: 1.32 };
  const OUT = { top: [0, -1], bottom: [0, 1], left: [-1, 0], right: [1, 0] };

  function supported() {
    try {
      return Boolean(window.THREE && document.createElement('canvas').getContext('webgl2'));
    } catch (error) { return false; }
  }

  function stateOf(bed, selected) {
    if (selected.indexOf(bed.id) !== -1) return 'selected';
    return bed.state === 'free' && !bed.selectable ? 'unavailable' : bed.state;
  }

  // ── Materials and shapes, made once per scene ──────────────────────────
  function canvasTexture(size, draw, color) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = size;
    draw(canvas.getContext('2d'), size);
    const texture = new THREE.CanvasTexture(canvas);
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    texture.anisotropy = 8;
    if (color) texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  }

  function random(seed) { // repeatable, so rooms don't change between draws
    let value = seed;
    return function () { value = (value * 16807) % 2147483647; return value / 2147483647; };
  }

  function planks(c, size) {
    const next = random(7);
    const rows = 8;
    const h = size / rows;
    for (let row = 0; row < rows; row += 1) {
      const joint = next() * size;
      for (let half = 0; half < 2; half += 1) {
        c.save();
        c.beginPath();
        const left = half ? joint : 0;
        const right = half ? size : joint;
        c.rect(left, row * h, right - left, h);
        c.clip();
        c.fillStyle = 'hsl(' + (29 + next() * 5) + ',' + (34 + next() * 10) + '%,' + (57 + next() * 9) + '%)';
        c.fillRect(left, row * h, right - left, h);
        for (let grain = 0; grain < 16; grain += 1) {
          const y = (row + next()) * h;
          c.strokeStyle = 'rgba(92,58,26,' + (0.04 + next() * 0.1) + ')';
          c.lineWidth = 0.6 + next() * 1.6;
          c.beginPath();
          c.moveTo(left, y);
          c.bezierCurveTo(left + size * 0.3, y + next() * 8 - 4, left + size * 0.6, y + next() * 8 - 4, right, y + next() * 4 - 2);
          c.stroke();
        }
        c.restore();
        c.fillStyle = 'rgba(60,36,16,.5)';
        c.fillRect(left, row * h, 1.6, h);
      }
      c.fillRect(0, row * h, size, 1.6);
    }
  }

  function weave(c, size) {
    const next = random(3);
    c.fillStyle = '#808080';
    c.fillRect(0, 0, size, size);
    for (let i = 0; i < 26; i += 1) { // soft creases
      const x = next() * size;
      const y = next() * size;
      const g = c.createRadialGradient(x, y, 0, x, y, 20 + next() * 60);
      g.addColorStop(0, next() > 0.5 ? 'rgba(255,255,255,.35)' : 'rgba(0,0,0,.35)');
      g.addColorStop(1, 'rgba(128,128,128,0)');
      c.fillStyle = g;
      c.fillRect(0, 0, size, size);
    }
    for (let i = 0; i < size; i += 3) {
      c.fillStyle = 'rgba(0,0,0,.10)';
      c.fillRect(i, 0, 1, size);
      c.fillRect(0, i, size, 1);
    }
  }

  function puff(geometry, amount) { // round a box into a pillow or a filled duvet
    geometry.computeBoundingBox();
    const box = geometry.boundingBox;
    const p = geometry.attributes.position;
    for (let i = 0; i < p.count; i += 1) {
      const x = p.getX(i) / box.max.x;
      const z = p.getZ(i) / box.max.z;
      p.setY(i, p.getY(i) * (1 - amount * Math.max(x * x, z * z)));
    }
    geometry.computeVertexNormals();
    return geometry;
  }

  function at(geometry, x, y, z) { return geometry.translate(x, y, z); }
  function box(w, h, d, x, y, z) { return at(new THREE.BoxGeometry(w, h, d), x, y, z); }
  function plain(list) { // RoundedBox is not indexed, boxes are: make them alike
    return THREE.mergeGeometries(list.map(function (g) { return g.index ? g.toNonIndexed() : g; }));
  }

  function makeKit() {
    const wood = canvasTexture(1024, planks, true);
    const cloth = canvasTexture(256, weave, false);
    function standard(options) { return new THREE.MeshStandardMaterial(options); }
    const materials = {
      floor: standard({ map: wood, roughness: 0.55 }),
      slab: standard({ color: '#c9ced6', roughness: 0.9 }),
      wall: standard({ color: '#e9e4d9', roughness: 0.92 }),
      trim: standard({ color: '#ffffff', roughness: 0.6 }),
      glass: new THREE.MeshBasicMaterial({ color: '#d7ebfb' }),
      door: standard({ color: '#9a6a3e', roughness: 0.5 }),
      frame: standard({ color: '#b07f4f', roughness: 0.5 }),
      metal: standard({ color: '#7d8590', roughness: 0.42, metalness: 0.55 }),
      mattress: standard({ color: '#e8e5dd', roughness: 0.95, bumpMap: cloth, bumpScale: 0.6 }),
      pillow: standard({ color: '#f3f2ee', roughness: 0.95, bumpMap: cloth, bumpScale: 2 }),
      lamp: standard({ color: '#fff3d6', emissive: '#ffd890', emissiveIntensity: 0.75, roughness: 0.8 }),
      bag: standard({ color: '#c2572f', roughness: 0.8 }),
      leaf: standard({ color: '#4c8a4f', roughness: 0.8 }),
      pot: standard({ color: '#e9e4da', roughness: 0.7 }),
      mark: standard({ color: '#ffae1a', emissive: '#ff9500', emissiveIntensity: 0.55, transparent: true, opacity: 0.88 }),
      hover: standard({ color: '#ffffff', transparent: true, opacity: 0.22, depthWrite: false }),
      hit: new THREE.MeshBasicMaterial(),
    };
    const duvets = {};
    Object.keys(DUVET).forEach(function (state) {
      duvets[state] = standard({ color: DUVET[state], roughness: 0.92, bumpMap: cloth, bumpScale: 4 });
    });
    const legs = [[-0.42, -0.93], [0.42, -0.93], [-0.42, 0.93], [0.42, 0.93]];
    const shapes = {
      single: plain([
        new THREE.RoundedBoxGeometry(0.94, 0.62, 0.05, 3, 0.02).translate(0, 0.53, -0.96),
        new THREE.RoundedBoxGeometry(0.94, 0.3, 0.05, 3, 0.02).translate(0, 0.33, 0.96),
        box(0.04, 0.14, 1.9, -0.45, 0.28, 0), box(0.04, 0.14, 1.9, 0.45, 0.28, 0), box(0.88, 0.03, 1.88, 0, 0.32, 0),
      ].concat(legs.map(function (l) { return box(0.07, 0.32, 0.07, l[0], 0.16, l[1]); }))),
      bunk: plain(legs.map(function (l) {
        return at(new THREE.CylinderGeometry(0.028, 0.028, 1.86, 12), l[0] * 1.09, 0.93, l[1] * 1.03);
      }).concat([0.28, 1.26].reduce(function (list, y) {
        return list.concat([
          box(0.035, 0.09, 1.9, -0.455, y, 0), box(0.035, 0.09, 1.9, 0.455, y, 0),
          box(0.9, 0.09, 0.035, 0, y, -0.955), box(0.9, 0.09, 0.035, 0, y, 0.955), box(0.88, 0.02, 1.88, 0, y + 0.05, 0),
        ]);
      }, []), [
        // guard rails, end rails, ladder
        box(0.025, 0.025, 1.9, -0.455, 1.68, 0), box(0.025, 0.025, 1.3, 0.455, 1.68, -0.3), box(0.025, 0.42, 0.025, 0.455, 1.48, 0.35),
        box(0.9, 0.025, 0.025, 0, 1.68, -0.955), box(0.9, 0.025, 0.025, 0, 1.68, 0.955),
        box(0.9, 0.025, 0.025, 0, 0.66, -0.955), box(0.9, 0.025, 0.025, 0, 0.66, 0.955),
        box(0.025, 1.72, 0.03, 0.5, 0.86, 0.45), box(0.025, 1.72, 0.03, 0.5, 0.86, 0.82),
      ], [0.3, 0.58, 0.86, 1.14].map(function (y) { return box(0.035, 0.03, 0.37, 0.5, y, 0.635); }))),
      mattress: at(new THREE.RoundedBoxGeometry(0.86, 0.17, 1.86, 4, 0.06), 0, 0.085, 0),
      duvet: at(puff(new THREE.RoundedBoxGeometry(0.93, 0.15, 1.24, 8, 0.07), 0.18), 0, 0.165, 0.3),
      fold: at(puff(new THREE.RoundedBoxGeometry(0.92, 0.09, 0.24, 6, 0.045), 0.1), 0, 0.225, -0.27),
      sleeper: at(new THREE.CapsuleGeometry(0.17, 0.85, 8, 16).rotateX(Math.PI / 2), 0, 0.2, 0.25).scale(1, 0.95, 1),
      pillow: at(puff(new THREE.RoundedBoxGeometry(0.62, 0.17, 0.38, 8, 0.08), 0.45), 0, 0.225, -0.68),
      linen: plain([0, 1, 2].map(function (i) { return new THREE.RoundedBoxGeometry(0.42, 0.06, 0.32, 3, 0.025).translate(0, 0.2 + i * 0.062, 0.45); })),
      hit: at(new THREE.BoxGeometry(1, 0.62, 2), 0, 0.2, 0),
      glow: at(new THREE.RoundedBoxGeometry(1, 0.36, 1.98, 3, 0.08), 0, 0.16, 0),
      stand: plain([new THREE.RoundedBoxGeometry(0.36, 0.42, 0.36, 3, 0.02).translate(0, 0.25, 0), box(0.2, 0.05, 0.02, 0, 0.32, 0.19)]),
      lampStem: at(new THREE.CylinderGeometry(0.05, 0.06, 0.14, 16), 0, 0.53, 0),
      lampShade: at(new THREE.CylinderGeometry(0.08, 0.12, 0.15, 20), 0, 0.67, 0),
      bag: plain([
        puff(new THREE.RoundedBoxGeometry(0.3, 0.42, 0.2, 5, 0.08), 0.12).translate(0, 0.22, 0),
        new THREE.RoundedBoxGeometry(0.22, 0.17, 0.08, 3, 0.03).translate(0, 0.15, 0.12),
      ]),
      pot: at(new THREE.CylinderGeometry(0.15, 0.11, 0.26, 20), 0, 0.13, 0),
      leaves: plain([0, 1, 2, 3, 4, 5, 6].map(function (i) {
        const leaf = new THREE.SphereGeometry(0.17, 10, 8).scale(0.45, 1.5, 0.16);
        return leaf.translate(0, 0.22, 0).rotateX(0.55 - (i % 2) * 0.25).rotateY(i * 0.9).translate(0, 0.28, 0);
      })),
    };
    // Seen from outside a room the same things need far fewer corners and draws.
    const nothing = function () { return new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute([], 3)); };
    const lite = {
      single: plain([box(0.94, 0.62, 0.05, 0, 0.53, -0.96), box(0.94, 0.3, 0.05, 0, 0.33, 0.96),
        box(0.94, 0.14, 1.9, 0, 0.28, 0)].concat(legs.map(function (l) { return box(0.07, 0.32, 0.07, l[0], 0.16, l[1]); }))),
      mattress: at(new THREE.RoundedBoxGeometry(0.86, 0.17, 1.86, 1, 0.05), 0, 0.085, 0),
      duvet: at(puff(new THREE.RoundedBoxGeometry(0.93, 0.15, 1.24, 2, 0.06), 0.18), 0, 0.165, 0.3),
      fold: nothing(),
      pillow: plain([at(puff(new THREE.RoundedBoxGeometry(0.62, 0.17, 0.38, 2, 0.07), 0.45), 0, 0.225, -0.68), box(0.92, 0.08, 0.24, 0, 0.22, -0.27)]),
      sleeper: at(new THREE.CapsuleGeometry(0.17, 0.85, 3, 8).rotateX(Math.PI / 2), 0, 0.2, 0.25),
      linen: box(0.42, 0.18, 0.32, 0, 0.26, 0.45),
      stand: box(0.36, 0.42, 0.36, 0, 0.25, 0),
      lampStem: nothing(),
      lampShade: at(new THREE.CylinderGeometry(0.08, 0.12, 0.2, 10), 0, 0.6, 0),
      bag: at(new THREE.RoundedBoxGeometry(0.3, 0.42, 0.24, 1, 0.07), 0, 0.22, 0),
    };
    return { materials: materials, duvets: duvets, shapes: shapes, lite: lite };
  }

  // ── Building the scene ─────────────────────────────────────────────────
  function mesh(kit, shape, material, parent) {
    const node = new THREE.Mesh(typeof shape === 'string' ? kit.shapes[shape] : shape, typeof material === 'string' ? kit.materials[material] : material);
    node.castShadow = node.receiveShadow = true;
    if (kit.lite[shape]) node.userData.shape = shape;
    parent.add(node);
    return node;
  }

  function slabGeometry(w, h, d) { // floorboards run at their real size in every room
    const geometry = new THREE.BoxGeometry(w, h, d);
    const p = geometry.attributes.position;
    const uv = geometry.attributes.uv;
    for (let i = 0; i < p.count; i += 1) uv.setXY(i, p.getX(i) / 1.6, p.getZ(i) / 1.6);
    return geometry;
  }

  // One side of a room, `length` long, centred on the origin and facing +z.
  function wallParts(length, height, opening) {
    const T = 0.09;
    if (!opening || height < 0.3) {
      return { wall: box(length, height, T, 0, height / 2, 0) };
    }
    const half = opening.width / 2;
    const side = (length - opening.width) / 2;
    const topOf = Math.min(opening.top, height);
    const list = [box(side, height, T, -(half + side / 2), height / 2, 0), box(side, height, T, half + side / 2, height / 2, 0)];
    if (height > opening.top) list.push(box(opening.width, height - opening.top, T, 0, (height + opening.top) / 2, 0));
    if (opening.bottom) list.push(box(opening.width, Math.min(opening.bottom, height), T, 0, Math.min(opening.bottom, height) / 2, 0));
    const parts = { wall: plain(list) };
    const middle = (opening.bottom + topOf) / 2;
    if (topOf > opening.bottom) {
      const tall = topOf - opening.bottom;
      parts.trim = plain([box(0.06, tall, T + 0.05, -half, middle, 0), box(0.06, tall, T + 0.05, half, middle, 0)]
        .concat(height >= opening.top ? [box(opening.width + 0.12, 0.06, T + 0.05, 0, opening.top, 0)] : [])
        .concat(opening.bottom ? [box(opening.width + 0.16, 0.04, T + 0.12, 0, opening.bottom, 0), box(0.035, tall, 0.04, 0, middle, 0)] : []));
      if (opening.bottom) parts.glass = box(opening.width, tall, 0.015, 0, middle, 0);
    }
    return parts;
  }

  function touches(room, side, rooms) { // another room directly behind this wall?
    return rooms.some(function (other) {
      if (other === room) return false;
      const alongX = other.x < room.x + room.w && room.x < other.x + other.w;
      const alongY = other.y < room.y + room.h && room.y < other.y + other.h;
      return { top: alongX && other.y + other.h === room.y, bottom: alongX && room.y + room.h === other.y,
        left: alongY && other.x + other.w === room.x, right: alongY && room.x + room.w === other.x }[side];
    });
  }

  function buildRoom(kit, room, rooms) {
    const group = new THREE.Group();
    group.position.set(room.x + room.w / 2, 0, room.y + room.h / 2);
    const node = { room: room, group: group, walls: [], beds: [], hits: [] };
    const floor = mesh(kit, slabGeometry(room.w - 0.04, 0.06, room.h - 0.04), 'floor', group);
    floor.position.y = -0.03;
    floor.castShadow = false;
    const pick = mesh(kit, new THREE.BoxGeometry(room.w, 1.6, room.h), 'hit', group);
    pick.position.y = 0.8;
    pick.visible = false;
    pick.userData.room = room.id;
    node.pick = pick;

    Object.keys(OUT).forEach(function (side) {
      const alongX = side === 'top' || side === 'bottom';
      const length = (alongX ? room.w : room.h) - 0.06;
      const isDoor = room.door === side;
      const opening = isDoor ? { width: Math.min(0.95, length - 0.4), bottom: 0, top: 2.05 }
        : touches(room, side, rooms) ? null : { width: Math.min(1.5, length - 0.6), bottom: 0.95, top: 2.05 };
      const wall = { out: OUT[side], variants: {} };
      ['overview', 'tall', 'near'].forEach(function (kind) {
        const holder = new THREE.Group();
        const parts = wallParts(length, WALL[kind], opening);
        Object.keys(parts).forEach(function (part) { mesh(kit, parts[part], part, holder); });
        if (isDoor && kind !== 'near') { // door standing ajar, opening into the room
          const tall = Math.min(2, WALL[kind]);
          const leaf = mesh(kit, box(opening.width - 0.06, tall, 0.04, (opening.width - 0.06) / 2, tall / 2, 0), 'door', holder);
          leaf.position.x = -opening.width / 2 + 0.03;
          leaf.rotation.y = 0.95;
          if (kind === 'tall') mesh(kit, at(new THREE.SphereGeometry(0.035, 12, 10), opening.width - 0.16, 1, 0.05), 'metal', leaf);
        }
        holder.rotation.y = { top: 0, bottom: Math.PI, left: Math.PI / 2, right: -Math.PI / 2 }[side];
        holder.position.set(OUT[side][0] * (room.w / 2 - 0.05), 0, OUT[side][1] * (room.h / 2 - 0.05));
        group.add(holder);
        wall.variants[kind] = holder;
      });
      node.walls.push(wall);
    });

    // Beds are placed in half-metre cells; shrink them together if a saved
    // room is too small for beds added later.
    const scale = Math.min(room.w * 2 / room.columns, room.h * 2 / room.rows, 1);
    const inside = new THREE.Group();
    inside.scale.setScalar(scale);
    group.add(inside);
    function taken(x, y, w, h) {
      return x < 0 || y < 0 || x + w > room.columns || y + h > room.rows || room.beds.some(function (bed) {
        const turned = bed.rotation === 90;
        return x < bed.x + (turned ? 4 : 2) && bed.x < x + w && y < bed.y + (turned ? 2 : 4) && bed.y < y + h;
      });
    }
    function cell(x, y) { return [(x - room.columns / 2) / 2, (y - room.rows / 2) / 2]; }

    room.beds.forEach(function (bed) {
      const turned = bed.rotation === 90;
      const w = turned ? 4 : 2;
      const h = turned ? 2 : 4;
      const middle = cell(bed.x + w / 2, bed.y + h / 2);
      const headFirst = turned ? bed.x + 2 <= room.columns / 2 : bed.y + 2 <= room.rows / 2;
      const place = new THREE.Group(); // local -z is the head of the bed
      place.position.set(middle[0], 0, middle[1]);
      place.rotation.y = turned ? (headFirst ? Math.PI / 2 : -Math.PI / 2) : (headFirst ? 0 : Math.PI);
      inside.add(place);
      if (bed.tier === 'single') mesh(kit, 'single', 'frame', place);
      if (bed.tier === 'lower') mesh(kit, 'bunk', 'metal', place);

      const deck = new THREE.Group();
      deck.position.y = DECK[bed.tier];
      place.add(deck);
      mesh(kit, 'mattress', 'mattress', deck);
      const item = {
        bed: bed, deck: deck, made: [mesh(kit, 'duvet', kit.duvets.free, deck), mesh(kit, 'fold', 'pillow', deck), mesh(kit, 'pillow', 'pillow', deck)],
        sleeper: mesh(kit, 'sleeper', kit.duvets.occupied, deck), linen: mesh(kit, 'linen', 'pillow', deck), glow: mesh(kit, 'glow', 'hover', deck),
      };
      item.glow.visible = false;
      item.glow.castShadow = item.glow.receiveShadow = false;
      const hit = mesh(kit, 'hit', 'hit', deck);
      hit.visible = false;
      hit.userData.bed = bed.id;
      node.hits.push(hit);
      node.beds.push(item);
      if (bed.tier !== 'upper') {
        // Bedside table and, for an occupied bed, a backpack: only on free floor.
        const spots = turned ? [[headFirst ? bed.x : bed.x + 3, bed.y + 2], [headFirst ? bed.x : bed.x + 3, bed.y - 1]]
          : [[bed.x + 2, headFirst ? bed.y : bed.y + 3], [bed.x - 1, headFirst ? bed.y : bed.y + 3]];
        const spot = spots.find(function (s) { return !taken(s[0], s[1], 1, 1); });
        if (spot) {
          const stand = new THREE.Group();
          const c = cell(spot[0] + 0.5, spot[1] + 0.5);
          stand.position.set(c[0], 0, c[1]);
          stand.rotation.y = place.rotation.y;
          inside.add(stand);
          mesh(kit, 'stand', 'frame', stand);
          mesh(kit, 'lampStem', 'metal', stand);
          mesh(kit, 'lampShade', 'lamp', stand).castShadow = false;
        }
        const foot = turned ? [headFirst ? bed.x + 4 : bed.x - 1, bed.y] : [bed.x, headFirst ? bed.y + 4 : bed.y - 1];
        if (!taken(foot[0], foot[1], 1, 1)) {
          const c = cell(foot[0] + 0.5, foot[1] + 0.5);
          item.bag = mesh(kit, 'bag', 'bag', inside);
          item.bag.position.set(c[0], 0, c[1]);
          item.bag.rotation.y = place.rotation.y + 0.3;
        }
      }
    });

    const corner = [[0, 0], [room.columns - 1, 0], [0, room.rows - 1], [room.columns - 1, room.rows - 1]]
      .find(function (s) { return !taken(s[0], s[1], 1, 1); });
    if (corner) {
      const plant = new THREE.Group();
      const c = cell(corner[0] + 0.5, corner[1] + 0.5);
      plant.position.set(c[0], 0, c[1]);
      inside.add(plant);
      mesh(kit, 'pot', 'pot', plant);
      mesh(kit, 'leaves', 'leaf', plant);
    }
    return node;
  }

  function dress(kit, item, state) {
    const bare = state === 'cleaning' || state === 'maintenance' || state === 'blocked';
    item.made.forEach(function (part) { part.visible = !bare; });
    item.linen.visible = state === 'cleaning';
    item.sleeper.visible = state === 'occupied';
    if (item.bag) item.bag.visible = state === 'occupied';
    if (!bare) item.made[0].material = kit.duvets[state] || kit.duvets.unavailable;
  }

  function create(host, handlers) {
    if (!supported()) return null;
    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch (error) { return null; }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.toneMapping = THREE.NeutralToneMapping;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.shadowMap.autoUpdate = false;
    renderer.localClippingEnabled = Boolean(handlers.shell);
    const canvas = renderer.domElement;
    canvas.setAttribute('aria-hidden', 'true');
    host.classList.add('rs');
    const labels = document.createElement('div');
    labels.className = 'rs-labels';
    labels.setAttribute('aria-hidden', 'true');
    const tools = document.createElement('div');
    tools.className = 'rs-tools';
    host.append(canvas, labels, tools);

    const scene = new THREE.Scene();
    const pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new THREE.RoomEnvironment(), 0.04).texture;
    scene.environmentIntensity = 0.42;
    pmrem.dispose();
    scene.add(new THREE.HemisphereLight('#ffffff', '#c9b498', 0.45));
    const sun = new THREE.DirectionalLight('#fff0d8', 2.5);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.bias = -0.0004;
    sun.shadow.normalBias = 0.02;
    scene.add(sun, sun.target);
    const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 400);
    const controls = new THREE.OrbitControls(camera, canvas);
    controls.enablePan = false;
    controls.enableDamping = true;
    controls.minPolarAngle = 0.12;
    controls.maxPolarAngle = 1.35;
    canvas.style.touchAction = 'pan-y'; // sideways turns the view, up/down still scrolls the page
    host.addEventListener('wheel', function (event) { // scrolling the page must not zoom; pinch and Ctrl do
      if (!event.ctrlKey && !event.metaKey) event.stopPropagation();
    }, true);

    const kit = makeKit();
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let world = null;
    let nodes = [];
    let levels = [];
    let shape = '';
    let view = null;
    let current = { floors: [], floor: null, room: null, selected: [], marked: [] };
    let shell = null;
    let pose = { cut: 0, lift: 1 }; // what is drawn: the shell up to `cut`, floors stacked (0) or apart (1)
    let goal = pose;
    let morph = null; // on the way from one to the other
    let furnished = false;
    let flight = null;
    let limits = [0, Infinity];
    let queued = false;
    let hovered = null;
    let tags = [];

    function redraw(shadows) {
      if (shadows) renderer.shadowMap.needsUpdate = true;
      if (queued) return;
      queued = true;
      requestAnimationFrame(frame);
    }

    function frame(now) {
      queued = false;
      if (!host.isConnected || !host.clientWidth) return;
      if (flight) {
        if (flight.start === null) flight.start = now;
        const t = Math.min((now - flight.start) / (flight.time || 750), 1);
        const ease = t * t * (3 - 2 * t);
        camera.position.lerpVectors(flight.fromEye, flight.toEye, ease);
        controls.target.lerpVectors(flight.fromTarget, flight.toTarget, ease);
        if (t === 1) settle();
        redraw();
      }
      if (morph) {
        if (morph.start === null) morph.start = now;
        const t = Math.min((now - morph.start) / 1100, 1);
        const part = function (from, to) { const k = Math.min(Math.max((t - from) / (to - from), 0), 1); return k * k * (3 - 2 * k); };
        const opening = goal.lift >= morph.from.lift; // walls off first, then floors apart; back the other way
        const spread = goal.lift !== morph.from.lift;
        setPose({
          cut: morph.from.cut + (goal.cut - morph.from.cut) * (!spread ? part(0, 1) : opening ? part(0, 0.6) : part(0.4, 1)),
          lift: morph.from.lift + (goal.lift - morph.from.lift) * (opening ? part(0.4, 1) : part(0, 0.6)),
        });
        if (t === 1) { morph = null; arrive(); }
        redraw(true);
      }
      if (controls.update()) redraw();
      hideNearWalls();
      renderer.render(scene, camera);
      placeTags();
    }

    // ── The building's outside ──
    function mode() {
      if (current.room !== null) return 'room';
      if (current.floor !== null) return 'floor';
      return shell && !current.open ? 'closed' : 'apart';
    }
    function yOf(index, lift) { return shell ? index * shell.height * (1 - lift) + levels[index].y * lift : levels[index].y; }
    function setPose(next) {
      pose = next;
      if (shell) shell.setCut(pose.cut);
      levels.forEach(function (level, index) { 
        level.group.position.y = yOf(index, pose.lift);
        if (shell && level.slab) level.slab.visible = pose.lift > 0 && current.room === null;
      });
    }
    function goalFor(kind) {
      if (kind === 'closed') return { cut: shell.top, lift: 0 };
      if (kind === 'floor') return { cut: current.floor * shell.height + shell.cutAbove, lift: 0 };
      if (kind === 'room') return goal;
      return { cut: -0.06, lift: 1 };
    }
    function arrive() { // everything is where it belongs
      const kind = mode();
      if (kind === 'closed') levels.forEach(function (level) { level.group.visible = false; });
      if (shell) shell.focus(kind === 'floor' ? current.floor : null, true);
      writeTags();
    }

    function settle() { // finish a camera move at once, so nothing can stop it halfway
      if (!flight) return;
      camera.position.copy(flight.toEye);
      controls.target.copy(flight.toTarget);
      controls.minDistance = limits[0];
      controls.maxDistance = limits[1];
      flight = null;
    }

    function hideNearWalls() { // a closed room opens on whichever side you look from
      const node = nodes.find(function (n) { return n.room.id === current.room; });
      if (!node) return;
      let changed = false;
      node.walls.forEach(function (wall) {
        const facing = wall.out[0] * (camera.position.x - controls.target.x) + wall.out[1] * (camera.position.z - controls.target.z) > 0;
        if (wall.variants.near.visible !== facing) changed = true;
        wall.variants.near.visible = facing;
        wall.variants.tall.visible = !facing;
      });
      if (changed) renderer.shadowMap.needsUpdate = true;
    }

    function rebuild() {
      if (shell) shell.dispose();
      shell = null;
      furnished = false;
      if (world) {
        scene.remove(world);
        const shared = Object.keys(kit.shapes).map(function (name) { return kit.shapes[name]; })
          .concat(Object.keys(kit.lite).map(function (name) { return kit.lite[name]; }));
        world.traverse(function (node) { if (node.geometry && shared.indexOf(node.geometry) === -1) node.geometry.dispose(); });
      }
      world = new THREE.Group();
      scene.add(world);
      nodes = [];
      levels = [];
      let y = 0;
      function edge(floor, front) { // where a floor starts at the back, or ends at the front
        return front ? Math.max.apply(null, floor.rooms.map(function (r) { return r.y + r.h; })) : Math.min.apply(null, floor.rooms.map(function (r) { return r.y; }));
      }
      current.floors.forEach(function (floor, index) {
        const group = new THREE.Group();
        // High enough above the floor below to see all the way into it.
        if (index) y += Math.max(3.4, Math.max(5, edge(floor, true) - edge(current.floors[index - 1], false)) * 0.62 + 1.9);
        world.add(group);
        const xs = floor.rooms.map(function (r) { return r.x; });
        const ys = floor.rooms.map(function (r) { return r.y; });
        const x0 = Math.min.apply(null, xs) - 0.35;
        const y0 = Math.min.apply(null, ys) - 0.35;
        const x1 = Math.max.apply(null, floor.rooms.map(function (r) { return r.x + r.w; })) + 0.35;
        const y1 = Math.max.apply(null, floor.rooms.map(function (r) { return r.y + r.h; })) + 0.35;
        levels.push({ group: group, slab: null, box: [x0, y0, x1, y1], y: y });
      });
      if (handlers.shell && levels.length) {
        shell = handlers.shell(current.floors);
        world.add(shell.group);
        // Spread apart, every floor is a full slice of the building.
        const depth = shell.foot[3] - shell.foot[1];
        levels.forEach(function (level, index) {
          level.box = shell.foot;
          level.y = index * Math.max(4, depth * 0.62 + 1.4);
        });
      }
      morph = null;
      goal = pose = null;
    }

    function furnish() {
      if (furnished) return;
      furnished = true;
      levels.forEach(function (level, index) {
        if (shell) {
          level.slab = shell.slice();
          level.group.add(level.slab);
        }
        const b = level.box;
        if (!level.slab) {
          level.slab = mesh(kit, new THREE.RoundedBoxGeometry(b[2] - b[0], 0.22, b[3] - b[1], 3, 0.06), 'slab', level.group);
          level.slab.position.set((b[0] + b[2]) / 2, -0.18, (b[1] + b[3]) / 2);
        }
        const rooms = current.floors[index].rooms;
        rooms.forEach(function (room) {
          const node = buildRoom(kit, room, rooms);
          node.level = index;
          level.group.add(node.group);
          nodes.push(node);
        });
      });
    }

    // Direction from the target to the camera, and the box that must fit.
    function wantedView() {
      const node = nodes.find(function (n) { return n.room.id === current.room; });
      if (node) {
        const y = yOf(node.level, goal.lift);
        const r = node.room;
        return { key: 'room' + r.id + y, dir: [0.62, 0.86, 1], box: [r.x, y - 0.1, r.y, r.x + r.w, y + 2.3, r.y + r.h] };
      }
      const shown = current.floor === null ? levels : levels.slice(current.floor, current.floor + 1);
      if (!shown.length) return null;
      if (shell && mode() !== 'apart') {
        const f = shell.foot;
        const closed = mode() === 'closed';
        const y = closed ? 0 : current.floor * shell.height;
        const whole = [f[0] - 2.5, -0.5, f[1] - 2, f[2] + 2.5, shell.top, f[3] + 4];
        return closed ? { key: 'closed', dir: [0.55, 0.36, 1], box: whole, parts: [[f[0] - 1.2, -0.5, f[1], f[2] + 1.2, shell.top - 0.6, f[3] + 2.2]] }
          : { key: 'storey' + current.floor, dir: [0.16, 1.05, 0.8], box: whole, parts: [[f[0], y - 0.6, f[1], f[2], y + 1.6, f[3]]] };
      }
      return {
        key: 'floor' + current.floor, dir: current.floor === null && levels.length > 1 ? [0.3, 0.62, 1] : [0, 1.15, 0.9],
        box: [Math.min.apply(null, shown.map(function (l) { return l.box[0]; })), shown[0].y - 0.3, Math.min.apply(null, shown.map(function (l) { return l.box[1]; })),
          Math.max.apply(null, shown.map(function (l) { return l.box[2]; })), shown[shown.length - 1].y + 1.2, Math.max.apply(null, shown.map(function (l) { return l.box[3]; }))],
        parts: shown.map(function (l) { return [l.box[0], l.y - 0.3, l.box[1], l.box[2], l.y + 1.8, l.box[3]]; }),
      };
    }

    function frameBox(wanted) {
      const b = wanted.box;
      const target = new THREE.Vector3((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2);
      const dir = new THREE.Vector3().fromArray(wanted.dir).normalize();
      const right = new THREE.Vector3(0, 1, 0).cross(dir).normalize();
      const up = dir.clone().cross(right);
      const tan = Math.tan(camera.fov * Math.PI / 360);
      // Floors differ in size, so fit each one rather than one box around all.
      const corners = [];
      (wanted.parts || [b]).forEach(function (part) {
        [part[0], part[3]].forEach(function (x) {
          [part[1], part[4]].forEach(function (y) {
            [part[2], part[5]].forEach(function (z) { corners.push(new THREE.Vector3(x, y, z)); });
          });
        });
      });
      [right, up].forEach(function (axis) { // bring the middle of what is drawn to the middle of the picture
        const along = corners.map(function (v) { return v.clone().sub(target).dot(axis); });
        target.addScaledVector(axis, (Math.min.apply(null, along) + Math.max.apply(null, along)) / 2);
      });
      let distance = 2;
      corners.forEach(function (corner) {
        const v = corner.clone().sub(target);
        const side = Math.max(Math.abs(v.dot(up)) / tan, Math.abs(v.dot(right)) / (tan * camera.aspect));
        distance = Math.max(distance, side + v.dot(dir));
      });
      distance *= 1.06;
      limits = [distance * 0.35, distance * 1.8];
      return { eye: target.clone().addScaledVector(dir, distance), target: target };
    }

    function aim(wanted, jump, arriving) {
      const view = frameBox(wanted);
      if (jump || calm) {
        flight = { toEye: view.eye, toTarget: view.target };
        settle();
        if (arriving && !calm) { // walk round to the front of the building once
          const arm = view.eye.clone().sub(view.target);
          camera.position.copy(view.target).add(arm.applyMatrix4(new THREE.Matrix4().makeRotationY(0.75)).multiplyScalar(1.12));
          flight = { start: null, time: 1700, fromEye: camera.position.clone(), toEye: view.eye, fromTarget: view.target.clone(), toTarget: view.target };
        }
      } else {
        controls.minDistance = 0;
        controls.maxDistance = Infinity;
        flight = { start: null, fromEye: camera.position.clone(), toEye: view.eye, fromTarget: controls.target.clone(), toTarget: view.target };
      }
      const b = wanted.box;
      const reach = Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) / 2 + 1;
      const middle = new THREE.Vector3((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2);
      sun.target.position.copy(middle);
      sun.position.copy(middle).add(new THREE.Vector3(-0.55, 1.5, 0.75).normalize().multiplyScalar(reach * 2));
      Object.assign(sun.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: 0.1, far: reach * 4 });
      sun.shadow.camera.updateProjectionMatrix();
    }

    function tag(text, className, note, position) {
      const node = document.createElement('span');
      node.className = 'rs-tag ' + className;
      node.textContent = text;
      if (note) {
        const small = document.createElement('small');
        small.textContent = note;
        node.appendChild(small);
      }
      labels.appendChild(node);
      tags.push({ node: node, position: position });
    }

    function writeTags() {
      labels.replaceChildren();
      tags = [];
      if (morph) return;
      const kind = mode();
      nodes.forEach(function (node) {
        if (!node.group.visible || !levels[node.level].group.visible) return;
        const room = node.room;
        const base = yOf(node.level, goal.lift);
        if (current.room === room.id) {
          node.beds.forEach(function (item) {
            const position = new THREE.Vector3();
            item.deck.getWorldPosition(position);
            // A lower bunk's middle is hidden by the bed above: label its open side.
            position.y += item.bed.tier === 'lower' ? 0.12 : 0.36;
            tag((MARKS[item.state] || '') + item.bed.label, 'is-' + item.state + (item.bed.tier === 'lower' ? ' is-lower' : ''), '', position);
          });
        } else if (current.room === null) {
          const quiet = current.marked.length && !node.beds.some(function (item) { return marked(item); });
          tag(room.name, 'is-room' + (room.free ? '' : ' is-full') + (quiet ? ' is-quiet' : current.marked.length ? ' is-marked' : ''), room.note !== undefined ? room.note : room.allowed === false ? room.gender_label + ' only' : room.free === undefined ? '' : room.free ? room.free + ' free' : 'Full',
            new THREE.Vector3(room.x + room.w / 2, base + 0.9, room.y + room.h / 2));
        }
      });
      if (kind === 'closed') {
        levels.forEach(function (_level, index) {
          tag(current.floors[index].name, 'is-floor', current.floors[index].note || '', new THREE.Vector3(shell.foot[0] - 0.1, index * shell.height + 1.5, shell.foot[3]));
        });
      } else if (kind === 'apart' && levels.length > 1) {
        levels.forEach(function (level, index) {
          tag(current.floors[index].name, 'is-floor', current.floors[index].note || '', shell ? new THREE.Vector3(level.box[2], yOf(index, goal.lift), (level.box[1] + level.box[3]) / 2) // clear of the rooms below
            : new THREE.Vector3(level.box[0], yOf(index, goal.lift) + 0.2, level.box[3]));
        });
      }
    }

    function placeTags() {
      const v = new THREE.Vector3();
      const w = host.clientWidth;
      const h = canvas.clientHeight;
      tags.forEach(function (item) {
        v.copy(item.position).project(camera);
        const shown = v.z < 1 && Math.abs(v.x) < 1.05 && Math.abs(v.y) < 1.05;
        item.node.style.visibility = shown ? '' : 'hidden';
        const half = item.node.offsetWidth / 2 + 4;
        const x = Math.min(Math.max((v.x + 1) * w / 2, half), Math.max(w - half, half));
        item.node.style.transform = 'translate(' + x.toFixed(1) + 'px,' + ((1 - v.y) * h / 2).toFixed(1) + 'px) translate(-50%,-50%)';
      });
    }

    function marked(item) { return current.marked.indexOf(item.bed.id) !== -1; }
    function showGlow(item) {
      item.glow.scale.setScalar(marked(item) ? 1.12 : 1);
      item.glow.material = marked(item) ? kit.materials.mark : kit.materials.hover;
      item.glow.visible = marked(item) || item.bed.id === hovered;
    }

    function update(next) {
      current = Object.assign({}, current, next);
      current.floors = current.floors.filter(function (floor) { return floor.rooms.length; });
      const key = JSON.stringify(current.floors.map(function (f) {
        return [f.id, f.rooms.map(function (r) {
          return [r.id, r.x, r.y, r.w, r.h, r.columns, r.rows, r.door, r.beds.map(function (b) { return [b.id, b.x, b.y, b.rotation, b.tier]; })];
        })];
      }));
      if (key !== shape) { shape = key; rebuild(); }
      if (!levels.length) { redraw(true); return; }
      const rooms = {};
      current.floors.forEach(function (f) { f.rooms.forEach(function (r) { rooms[r.id] = r; }); });
      const focus = rooms[current.room] ? current.room : null;
      current.room = focus;
      const kind = mode();
      const inside = kind !== 'closed';
      if (inside) furnish();
      hovered = null;
      nodes.forEach(function (node) {
        node.room = rooms[node.room.id];
        const alone = focus === node.room.id;
        node.group.visible = focus === null || alone;
        if (!alone) {
          node.walls.forEach(function (wall) {
            wall.variants.overview.visible = true;
            wall.variants.tall.visible = wall.variants.near.visible = false;
          });
        } else {
          node.walls.forEach(function (wall) { wall.variants.overview.visible = false; });
        }
        node.beds.forEach(function (item, index) {
          item.bed = node.room.beds[index];
          item.state = stateOf(item.bed, current.selected);
          dress(kit, item, item.state);
          showGlow(item);
        });
      });
      const focusNode = nodes.find(function (n) { return n.room.id === focus; });
      levels.forEach(function (level, index) {
        // The closed building keeps its rooms in view until the walls are back.
        if (inside) level.group.visible = focusNode ? focusNode.level === index : current.floor === null || current.floor === index;
        if (level.slab && !shell) level.slab.visible = !focusNode;
      });
      nodes.forEach(function (node) {
        const wanted = node === focusNode;
        if (node.detailed === wanted) return;
        node.detailed = wanted;
        node.group.traverse(function (part) {
          const shape = part.userData.shape;
          if (shape) part.geometry = (wanted ? kit.shapes : kit.lite)[shape];
        });
      });
      const before = goal;
      goal = shell ? goalFor(kind) || { cut: shell.top, lift: 0 } : { cut: 0, lift: 1 };
      if (shell) {
        shell.dress(current.floors);
        shell.hover(null);
        shell.group.visible = kind !== 'room';
        shell.focus(kind === 'floor' ? current.floor : null, false);
      }
      if (!before || calm || kind === 'room') { morph = null; setPose(goal); arrive(); }
      else if (goal.cut !== before.cut || goal.lift !== before.lift) morph = { start: null, from: pose };
      else if (!morph) arrive();
      world.updateMatrixWorld(true);
      const wanted = wantedView();
      if (wanted) {
        const viewKey = wanted.key + wanted.box.join();
        if (viewKey !== view) { aim(wanted, view === null, kind === 'closed'); view = viewKey; }
      }
      writeTags();
      redraw(true);
    }

    function resize() {
      const w = host.clientWidth;
      const h = host.clientHeight;
      if (!w || !h) return;
      host.classList.toggle('rs-small', w < 520);
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      const wanted = view && wantedView();
      if (wanted) aim(wanted, true);
      redraw(true);
    }

    // ── Touching rooms and beds ──────────────────────────────────────────
    const ray = new THREE.Raycaster();
    function find(event) {
      const area = canvas.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2((event.clientX - area.left) / area.width * 2 - 1, 1 - (event.clientY - area.top) / area.height * 2), camera);
      const focusNode = nodes.find(function (n) { return n.room.id === current.room; });
      if (mode() === 'closed') {
        const storey = ray.intersectObjects(shell.picks, false)[0];
        return storey ? storey.object.userData : null;
      }
      const targets = focusNode ? focusNode.hits : nodes.filter(function (n) { return levels[n.level].group.visible; }).map(function (n) { return n.pick; });
      const found = ray.intersectObjects(targets, false)[0];
      return found ? found.object.userData : null;
    }
    let down = null;
    host.addEventListener('pointerdown', settle, true); // before OrbitControls sees it
    canvas.addEventListener('pointerdown', function (event) { down = [event.clientX, event.clientY]; });
    canvas.addEventListener('pointerup', function (event) {
      const still = down && Math.hypot(event.clientX - down[0], event.clientY - down[1]) < 7;
      down = null;
      const target = still && find(event);
      if (!target) return;
      if (target.floor !== undefined && handlers.onFloor) handlers.onFloor(target.floor);
      else if (target.bed && handlers.onBed) handlers.onBed(target.bed);
      else if (target.room && handlers.onRoom) handlers.onRoom(target.room);
    });
    canvas.addEventListener('pointermove', function (event) {
      if (event.pointerType === 'touch' || down) return;
      const target = find(event);
      canvas.style.cursor = target ? 'pointer' : 'grab';
      const storey = target && target.floor !== undefined;
      const id = storey ? 'storey' + target.floor : target && target.bed ? target.bed : null;
      if (id === hovered) return;
      hovered = id;
      if (shell) shell.hover(storey ? target.floor : null);
      nodes.forEach(function (node) { node.beds.forEach(function (item) { showGlow(item); }); });
      redraw();
    });

    function tool(icon, text, action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = icon;
      button.title = text;
      button.setAttribute('aria-label', text);
      button.addEventListener('click', action);
      tools.appendChild(button);
    }
    function turn(angle) {
      settle();
      const arm = camera.position.clone().sub(controls.target).applyMatrix4(new THREE.Matrix4().makeRotationY(angle));
      flight = calm ? null : { start: null, fromEye: camera.position.clone(), toEye: controls.target.clone().add(arm), fromTarget: controls.target.clone(), toTarget: controls.target.clone() };
      if (calm) camera.position.copy(controls.target).add(arm);
      redraw();
    }
    function zoom(factor) {
      settle();
      const arm = camera.position.clone().sub(controls.target);
      arm.setLength(Math.min(Math.max(arm.length() * factor, controls.minDistance), controls.maxDistance));
      camera.position.copy(controls.target).add(arm);
      redraw();
    }
    tool('⟲', 'Turn left', function () { turn(-Math.PI / 4); });
    tool('⟳', 'Turn right', function () { turn(Math.PI / 4); });
    tool('+', 'Zoom in', function () { zoom(0.8); });
    tool('−', 'Zoom out', function () { zoom(1.25); });

    controls.addEventListener('change', function () { redraw(); });
    canvas.addEventListener('webglcontextrestored', function () { redraw(true); });
    new ResizeObserver(resize).observe(host);
    resize();
    return { update: update, element: host };
  }

  // Loads three.js the first time a 3D view is needed.
  let loading = null;
  function load(url) {
    if (window.THREE) return Promise.resolve();
    if (!loading) {
      loading = new Promise(function (resolve, reject) {
        const script = document.createElement('script');
        script.src = url;
        script.onload = resolve;
        script.onerror = function () { loading = null; reject(new Error('Could not load the 3D view.')); };
        document.head.appendChild(script);
      });
    }
    return loading;
  }

  window.RoomScene = { create: create, load: load, supported: supported };
}());
