import {
  Bird,
  Building2,
  Camera,
  Car,
  CloudSun,
  Fish,
  Mountain,
  MountainSnow,
  PawPrint,
  Plane,
  Rocket,
  Ship,
  TrainFront,
  Waves,
  type LucideIcon,
} from "lucide-react";

const ICON: Record<string, LucideIcon> = {
  street: Car,
  skyline: Building2,
  harbour: Ship,
  weather: CloudSun,
  space: Rocket,
  landscape: Mountain,
  wildlife: PawPrint,
  bird: Bird,
  aquarium: Fish,
  rail: TrainFront,
  airport: Plane,
  beach: Waves,
  mountain: MountainSnow,
};

/** A small icon for the kind of cam, beside its title (decorative: the kind is also written out). */
export function CategoryIcon({ category }: { category: string }) {
  const Icon = ICON[category] ?? Camera;
  return (
    <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-md border border-border bg-surface-2 text-muted">
      <Icon className="size-5" />
    </span>
  );
}
