import { useEffect, useRef, useState } from "react";

export interface NavOilIconProps {
  src: string;
  size: number;
  active: boolean;
  bounceSeq?: number;
}

export function NavOilIcon({ src, size, active, bounceSeq = 0 }: NavOilIconProps) {
  const [animTick, setAnimTick] = useState(0);
  const [isBouncing, setIsBouncing] = useState(false);
  const prevActiveRef = useRef(active);
  const prevSeqRef = useRef(bounceSeq);
  const lastTriggerRef = useRef(0);

  const triggerBounce = () => {
    lastTriggerRef.current = Date.now();
    setAnimTick((n) => n + 1);
    setIsBouncing(true);
  };

  useEffect(() => {
    if (bounceSeq !== prevSeqRef.current) {
      prevSeqRef.current = bounceSeq;
      triggerBounce();
    }
  }, [bounceSeq]);

  useEffect(() => {
    const becameActive = active && !prevActiveRef.current;
    prevActiveRef.current = active;
    if (becameActive && Date.now() - lastTriggerRef.current > 80) {
      triggerBounce();
    }
  }, [active]);

  const currentAnimName =
    animTick % 2 === 1 ? "nav-oil-bounce-a" : "nav-oil-bounce-b";
  const bounceClass = isBouncing ? currentAnimName : "";

  return (
    <span
      className="nav-oil-icon"
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <img
        src={src}
        alt=""
        width={size}
        height={size}
        draggable={false}
        data-active={active ? "true" : "false"}
        className={`nav-oil-icon-img ${bounceClass}`.trim()}
        onAnimationEnd={(e) => {
          if (e.animationName === currentAnimName) {
            setIsBouncing(false);
          }
        }}
      />
    </span>
  );
}
