import { Navigate, Route, Routes } from "react-router-dom";
import Sidebar from "./components/Sidebar";
import ChangfengPage from "./pages/ChangfengPage";
import PengchengPage from "./pages/PengchengPage";
import XuehaiPage from "./pages/XuehaiPage";

export default function App() {
  return (
    <div className="workbench">
      <Sidebar />
      <main className="main-col">
        <Routes>
          <Route path="/" element={<ChangfengPage />} />
          <Route path="/xuehai" element={<XuehaiPage />} />
          <Route path="/pengcheng" element={<PengchengPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </div>
  );
}
