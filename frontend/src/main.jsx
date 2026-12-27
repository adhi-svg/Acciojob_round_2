import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink, Routes, Route } from "react-router-dom";
import axios from "axios";
import { MapContainer, TileLayer, Marker, Popup } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import "./styles.css";

const api = axios.create({ baseURL: "" });

function AppShell() {
  const [actors, setActors] = useState(null);
  const [loading, setLoading] = useState(false);
  const [actorError, setActorError] = useState("");

  async function createActors() {
    setLoading(true);
    setActorError("");
    try {
      const response = await api.post("/api/eval/actors", {
        riders: 100,
        restaurants: 10,
        customers: 20,
        near: { lat: 11.0168, lng: 76.9558 },
        rider_capacity: 2,
      });
      setActors(response.data);
      localStorage.setItem("tomatox_actors", JSON.stringify(response.data));
    } catch (requestError) {
      setActors(null);
      localStorage.removeItem("tomatox_actors");
      setActorError(requestError.response?.data?.detail || "Could not create evaluation actors.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const saved = localStorage.getItem("tomatox_actors");
    if (saved) setActors(JSON.parse(saved));
  }, []);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand"><span>TX</span><b>TomatoX</b></div>
        <nav>
          <NavLink to="/">Dashboard</NavLink>
          <NavLink to="/dispatch">Live Dispatch</NavLink>
          <NavLink to="/orders">Orders</NavLink>
          <NavLink to="/rider">Rider</NavLink>
          <NavLink to="/tracking">Customer Tracking</NavLink>
        </nav>
        <button className="actor-button" onClick={createActors} disabled={loading}>
          {loading ? "Creating..." : "Create Evaluation Actors"}
        </button>
        {actorError && <p className="muted">{actorError}</p>}
      </aside>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard actors={actors} />} />
          <Route path="/dispatch" element={<DispatchMap />} />
          <Route path="/orders" element={<Orders actors={actors} />} />
          <Route path="/rider" element={<Rider actors={actors} />} />
          <Route path="/tracking" element={<Tracking actors={actors} />} />
        </Routes>
      </main>
    </div>
  );
}

function Card({ label, value, tone = "default" }) {
  return <article className={`metric-card ${tone}`}><p>{label}</p><strong>{value}</strong></article>;
}

function Dashboard({ actors }) {
  const [stats, setStats] = useState(null);
  const [error, setError] = useState("");
  const [adminToken, setAdminToken] = useState(() => localStorage.getItem("tomatox_admin_token") || "");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loggingIn, setLoggingIn] = useState(false);

  useEffect(() => {
    if (!adminToken) return;
    api.get("/api/admin/stats", { headers: { Authorization: `Bearer ${adminToken}` } })
      .then(response => setStats(response.data))
      .catch(() => setError("Could not load operational statistics. Check your admin access."));
  }, [actors, adminToken]);

  async function login(event) {
    event.preventDefault();
    setLoggingIn(true);
    setLoginError("");
    try {
      const response = await api.post("/api/auth/login", { email, password });
      if (response.data.role !== "admin") {
        setLoginError("This account does not have administrator access.");
        return;
      }
      localStorage.setItem("tomatox_admin_token", response.data.access_token);
      setAdminToken(response.data.access_token);
      setPassword("");
      setError("");
    } catch (requestError) {
      setLoginError(requestError.response?.data?.detail || "Could not sign in.");
    } finally {
      setLoggingIn(false);
    }
  }

  return (
    <>
      <header className="page-header"><div><p className="eyebrow">OPERATIONS OVERVIEW</p><h1>Dispatch control</h1></div><span className="live-pill">Live</span></header>
      {adminToken && <button onClick={() => {
        localStorage.removeItem("tomatox_admin_token");
        setAdminToken("");
        setStats(null);
        setError("");
      }}>Sign out</button>}
      <section className="metrics">
        <Card label="Total orders" value={stats?.total_orders ?? "—"} />
        <Card label="Active orders" value={stats?.active_orders ?? "—"} tone="orange" />
        <Card label="Completed" value={stats?.completed_orders ?? "—"} tone="green" />
        <Card label="Available riders" value={stats?.available_riders ?? "—"} tone="blue" />
        <Card label="Busy riders" value={stats?.busy_riders ?? "—"} tone="red" />
        <Card label="Pending assignments" value={stats?.pending_assignments ?? "—"} tone="purple" />
      </section>
      {error && <p className="muted">{error}</p>}
      {!adminToken && <section className="panel">
        <h2>Administrator sign in</h2>
        <form className="tracking-form" onSubmit={login}>
          <input type="email" autoComplete="username" value={email} onChange={event => setEmail(event.target.value)} placeholder="Admin email" required />
          <input type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} placeholder="Password" required />
          <button type="submit" disabled={loggingIn}>{loggingIn ? "Signing in..." : "Sign in"}</button>
        </form>
        {loginError && <p className="muted">{loginError}</p>}
      </section>}
      <section className="panel">
        <h2>Delivery environment</h2>
        {actors ? (
          <div className="actor-grid">
            <div><b>{actors.riders.length}</b><span>Riders</span></div>
            <div><b>{actors.restaurants.length}</b><span>Restaurants</span></div>
            <div><b>{actors.customers.length}</b><span>Customers</span></div>
          </div>
        ) : <p className="muted">Create evaluation actors to initialize the live environment.</p>}
      </section>
    </>
  );
}

function DispatchMap() {
  const center = [11.0168, 76.9558];
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const token = localStorage.getItem("tomatox_admin_token");
    if (!token) {
      setError("Sign in as an administrator to load live dispatch data.");
      return;
    }
    setLoading(true);
    api.get("/api/riders/live", { headers: { Authorization: `Bearer ${token}` } })
      .then(response => setData(response.data))
      .catch(requestError => setError(requestError.response?.data?.detail || "Could not load live dispatch data."))
      .finally(() => setLoading(false));
  }, []);

  return (
    <>
      <header className="page-header"><div><p className="eyebrow">LIVE NETWORK</p><h1>Dispatch map</h1></div></header>
      {loading && <p className="muted">Loading live dispatch data...</p>}
      {error && <p className="muted">{error}</p>}
      <section className="map-panel">
        <MapContainer center={center} zoom={13} className="map">
          <TileLayer attribution="&copy; OpenStreetMap" url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
          {data?.riders.filter(rider => rider.lat !== null && rider.lng !== null).map(rider => (
            <Marker key={rider.id} position={[rider.lat, rider.lng]}>
              <Popup>{rider.name}<br />{rider.active_order_count}/{rider.capacity} active orders<br />{rider.available ? "Available" : "Unavailable"}</Popup>
            </Marker>
          ))}
          {data?.restaurants.map(restaurant => (
            <Marker key={restaurant.id} position={[restaurant.lat, restaurant.lng]}>
              <Popup>{restaurant.name}</Popup>
            </Marker>
          ))}
        </MapContainer>
        {data && !data.riders.some(rider => rider.lat !== null && rider.lng !== null) &&
          <p className="muted">No live rider locations are available.</p>}
      </section>
    </>
  );
}

function Orders({ actors }) {
  const [orders, setOrders] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!actors) return;
    const token = actors.customers[0]?.token;
    if (!token) return;
    setLoading(true);
    setError("");
    api.get("/api/orders", { headers: { Authorization: `Bearer ${token}` } })
      .then(response => setOrders(response.data))
      .catch(() => setError("Could not load orders."))
      .finally(() => setLoading(false));
  }, [actors]);
  return (
    <>
      <header className="page-header"><div><p className="eyebrow">OPERATIONS</p><h1>Orders</h1></div></header>
      <section className="panel table-wrap">
        <table><thead><tr><th>Order</th><th>Customer</th><th>Restaurant</th><th>Total</th><th>Status</th><th>Rider</th></tr></thead>
          <tbody>{orders.map(order => <tr key={order.id}><td>{order.id}</td><td>{order.customer_id}</td><td>{order.restaurant_id}</td><td>₹{order.total}</td><td><span className="status">{order.status}</span></td><td>{order.assigned_rider_id || "Unassigned"}</td></tr>)}</tbody>
        </table>
        {loading && <p className="muted empty">Loading orders...</p>}
        {!loading && error && <p className="muted empty">{error}</p>}
        {!loading && !error && !orders.length && <p className="muted empty">No orders loaded.</p>}
      </section>
    </>
  );
}

function Rider({ actors }) {
  const [selected, setSelected] = useState("");
  const [offers, setOffers] = useState([]);
  const [error, setError] = useState("");
  const riders = actors?.riders.slice(0, 12) || [];
  useEffect(() => {
    if (!selected || !actors) return;
    const rider = actors.riders.find(item => item.id === selected);
    if (!rider) return;
    api.get(`/api/riders/${selected}/offers`, { headers: { Authorization: `Bearer ${rider.token}` } })
      .then(response => setOffers(response.data.offers))
      .catch(() => setError("Could not load rider offers."));
  }, [selected, actors]);
  async function respond(offerId, action) {
    const rider = actors.riders.find(item => item.id === selected);
    if (!rider) return;
    try {
      await api.post(`/api/riders/${selected}/offers/${offerId}/${action}`, null, {
        headers: { Authorization: `Bearer ${rider.token}` },
      });
      setOffers(current => current.filter(offer => offer.offer_id !== offerId));
      setError("");
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Offer action failed.");
    }
  }
  return (
    <>
      <header className="page-header"><div><p className="eyebrow">RIDER CONSOLE</p><h1>Available riders</h1></div></header>
      <section className="rider-grid">{riders.map(rider => <button className="rider-card" key={rider.id} onClick={() => setSelected(rider.id)}><span className="avatar">{rider.id.slice(-3)}</span><div><b>{rider.id}</b><p>Capacity {rider.capacity}</p></div><span className="status">SELECT</span></button>)}</section>
      {selected && <section className="panel"><h2>Offers for {selected}</h2>{offers.map(offer => <div className="offer-row" key={offer.offer_id}><b>{offer.order_id}</b><span>{offer.offer_id}</span><button onClick={() => respond(offer.offer_id, "accept")}>Accept</button><button onClick={() => respond(offer.offer_id, "reject")}>Reject</button></div>)}{!offers.length && <p className="muted">No pending offers.</p>}</section>}
      {error && <p className="muted">{error}</p>}
      {!riders.length && <section className="panel"><p className="muted">Create evaluation actors to view riders.</p></section>}
    </>
  );
}

function Tracking({ actors }) {
  const [orderId, setOrderId] = useState("");
  const [events, setEvents] = useState([]);
  const [error, setError] = useState("");
  async function startTracking(event) {
    event.preventDefault();
    if (!actors || !orderId) return;
    const customer = actors.customers[0];
    setEvents([]);
    setError("");
    try {
      const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}/track`, {
        headers: { Authorization: `Bearer ${customer.token}` },
      });
      if (!response.ok) {
        const body = await response.json();
        throw new Error(body.detail || "Unable to track order.");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() || "";
        for (const chunk of chunks) {
          if (!chunk.startsWith("data: ")) continue;
          try {
            setEvents(current => [JSON.parse(chunk.slice(6)), ...current].slice(0, 20));
          } catch {
            // Ignore malformed stream entries.
          }
        }
      }
    } catch (streamError) {
      setError(streamError.message);
    }
  }
  return (
    <>
      <header className="page-header"><div><p className="eyebrow">CUSTOMER EXPERIENCE</p><h1>Live delivery tracking</h1></div></header>
      <section className="panel tracking-panel">
        <form className="tracking-form" onSubmit={startTracking}>
          <input value={orderId} onChange={event => setOrderId(event.target.value)} placeholder="Enter order ID" />
          <button type="submit" disabled={!actors}>Start SSE tracking</button>
        </form>
        {error && <p className="muted">{error}</p>}
        <div className="event-list">{events.map((item, index) => <pre key={index}>{JSON.stringify(item, null, 2)}</pre>)}</div>
        {!events.length && !error && <p className="muted">Create an order, then enter its real order ID.</p>}
      </section>
    </>
  );
}

createRoot(document.getElementById("root")).render(<BrowserRouter><AppShell /></BrowserRouter>);
