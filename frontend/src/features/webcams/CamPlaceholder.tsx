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

import { cn } from "@/lib/utils";

import { categoryLabel } from "./webcams";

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

/**
 * A neutral tile per kind of cam. The API has no picture or last frame per cam, and the feeds
 * are not hotlinked from their sites: the live picture is in Watch once the cam is added.
 */
export function CamPlaceholder({ category, className }: { category: string; className?: string }) {
  const Icon = ICON[category] ?? Camera;
  return (
    <div
      role="img"
      aria-label={`${categoryLabel(category)}: no preview picture; the live view opens in Watch`}
      data-testid="cam-placeholder"
      className={cn("flex aspect-video w-full flex-col items-center justify-center gap-2 rounded-md border border-border bg-surface-2 text-muted", className)}
    >
      <Icon aria-hidden="true" className="size-8" />
      <span className="text-xs">No preview: the live view opens in Watch</span>
    </div>
  );
}
