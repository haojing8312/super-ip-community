import "./brand.css";
import { useTenantBrand } from "./TenantBrand";

export default function BrandMark() {
  const brand = useTenantBrand();
  return (
    <img
      className="brandmark superip-brandmark"
      src={brand.logoUrl || "/brand/superip-128.png"}
      alt={brand.name}
      onError={event => { if (event.currentTarget.src !== new URL("/brand/superip-128.png", location.href).href) event.currentTarget.src = "/brand/superip-128.png"; }}
      width={40}
      height={40}
      draggable={false}
    />
  );
}
