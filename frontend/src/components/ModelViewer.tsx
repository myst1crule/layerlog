import { useEffect, useRef, useState } from "react";
import { Icon } from "./Icon";

/** Interactive 3D preview of an STL / OBJ (3MF is converted to STL by the server). */
export function ModelViewer({ url, format, color = "#f97316" }: { url: string; format: "stl" | "obj"; color?: string }) {
  const mount = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<{ x: number; y: number; z: number; triangles: number } | null>(null);

  useEffect(() => {
    const el = mount.current;
    if (!el) return;
    let disposed = false;
    let cleanup = () => {};
    setStatus("loading");
    setError(null);

    (async () => {
      const THREE = await import("three");
      const { OrbitControls } = await import("three/examples/jsm/controls/OrbitControls.js");
      const res = await fetch(url);
      if (!res.ok) {
        let message = `Preview failed (${res.status})`;
        try {
          message = (await res.json()).detail ?? message;
        } catch {
          /* ignore */
        }
        throw new Error(message);
      }
      const buffer = await res.arrayBuffer();
      if (disposed) return;

      let geometry: import("three").BufferGeometry;
      if (format === "obj") {
        const { OBJLoader } = await import("three/examples/jsm/loaders/OBJLoader.js");
        const group = new OBJLoader().parse(new TextDecoder().decode(buffer));
        const { mergeGeometries } = await import("three/examples/jsm/utils/BufferGeometryUtils.js");
        const parts: import("three").BufferGeometry[] = [];
        group.traverse((child) => {
          const mesh = child as import("three").Mesh;
          if (mesh.isMesh) {
            const g = mesh.geometry.clone();
            g.deleteAttribute("uv");
            if (g.index) parts.push(g.toNonIndexed());
            else parts.push(g);
          }
        });
        geometry = mergeGeometries(parts) ?? new THREE.BufferGeometry();
        geometry.rotateX(Math.PI / 2); // OBJ is usually Y-up; normalise to Z-up like STL
      } else {
        const { STLLoader } = await import("three/examples/jsm/loaders/STLLoader.js");
        geometry = new STLLoader().parse(buffer);
      }
      geometry.computeVertexNormals();
      geometry.computeBoundingBox();
      const box = geometry.boundingBox!;
      const size = new THREE.Vector3();
      box.getSize(size);
      const center = new THREE.Vector3();
      box.getCenter(center);
      // sit the model on the plate, centred
      geometry.translate(-center.x, -center.y, -box.min.z);
      setInfo({ x: size.x, y: size.y, z: size.z, triangles: geometry.attributes.position.count / 3 });

      const styles = getComputedStyle(el);
      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(40, el.clientWidth / el.clientHeight, 0.1, 100000);
      camera.up.set(0, 0, 1);
      const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
      renderer.setSize(el.clientWidth, el.clientHeight);
      el.appendChild(renderer.domElement);

      // very dark filament colors vanish against the dark viewer background
      const tint = new THREE.Color(color);
      const visible = tint.getHSL({ h: 0, s: 0, l: 0 }).l < 0.18 ? new THREE.Color("#f97316") : tint;
      const material = new THREE.MeshStandardMaterial({ color: visible, roughness: 0.55, metalness: 0.05, flatShading: false });
      const mesh = new THREE.Mesh(geometry, material);
      scene.add(mesh);

      scene.add(new THREE.HemisphereLight(0xffffff, 0x404050, 1.6));
      const key = new THREE.DirectionalLight(0xffffff, 1.6);
      key.position.set(1, -1.5, 2);
      scene.add(key);
      const rim = new THREE.DirectionalLight(0xffffff, 0.6);
      rim.position.set(-1.5, 1, 0.8);
      scene.add(rim);

      const radius = Math.max(size.x, size.y, size.z, 1);
      const plate = Math.max(size.x, size.y) * 1.6 + 20;
      const gridColor = styles.getPropertyValue("--border").trim() || "#333";
      const grid = new THREE.GridHelper(plate, Math.max(4, Math.round(plate / 10)), gridColor, gridColor);
      grid.rotation.x = Math.PI / 2;
      scene.add(grid);

      camera.position.set(radius * 1.4, -radius * 1.8, radius * 1.3);
      const controls = new OrbitControls(camera, renderer.domElement);
      controls.target.set(0, 0, size.z / 2);
      controls.enableDamping = true;
      controls.update();

      let frame = 0;
      const animate = () => {
        frame = requestAnimationFrame(animate);
        controls.update();
        renderer.render(scene, camera);
      };
      animate();
      const resize = new ResizeObserver(() => {
        if (!el.clientWidth || !el.clientHeight) return;
        camera.aspect = el.clientWidth / el.clientHeight;
        camera.updateProjectionMatrix();
        renderer.setSize(el.clientWidth, el.clientHeight);
      });
      resize.observe(el);
      setStatus("ready");

      cleanup = () => {
        cancelAnimationFrame(frame);
        resize.disconnect();
        controls.dispose();
        geometry.dispose();
        material.dispose();
        renderer.dispose();
        renderer.domElement.remove();
      };
    })().catch((err: Error) => {
      if (!disposed) {
        setStatus("error");
        setError(err.message);
      }
    });

    return () => {
      disposed = true;
      cleanup();
    };
  }, [url, format, color]);

  return (
    <div className="viewer">
      <div className="viewer-canvas" ref={mount} />
      {status === "loading" && (
        <div className="viewer-overlay">
          <span className="spinner" /> Loading model…
        </div>
      )}
      {status === "error" && (
        <div className="viewer-overlay">
          <Icon name="alert" /> {error}
        </div>
      )}
      {status === "ready" && info && (
        <div className="viewer-info mono small">
          {info.x.toFixed(1)} × {info.y.toFixed(1)} × {info.z.toFixed(1)} mm · {Math.round(info.triangles).toLocaleString()} tris
        </div>
      )}
    </div>
  );
}
