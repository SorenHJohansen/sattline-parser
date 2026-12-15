"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: DurationFormats"
(* EDGE CASE: All documented valid duration literal forms in one file.
   Covers Duration_Value wrapper form in every supported format variation.
   All forms must pass strict validation without error.
   Expected: strict syntax-check passes.
   Probe 2026-10-01: the real parser accepts every declaration form below, but
   rejects *comparing* durations or times -- "Only integer and real allowed for
   this operator" for exactly the statement that used to be here. No probed form
   of legal duration/time usage exists, so the variables are declared and left
   alone. See invalid/NonNumericComparisonOperand.s.
   D01-D03 full "d h m s ms" forms; D04-D06 short forms (h/m/s);
   D07-D10 combined forms; D11-D13 fractional seconds and unit forms; D14 underscore separator; D15 fractional final component. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   D01: duration  := Duration_Value "0d0h0m0s0ms";
   D02: duration  := Duration_Value "1d2h3m4s500ms";
   D03: duration  := Duration_Value "-0d0h5m0s0ms";

   D04: duration  := Duration_Value "1h";
   D05: duration  := Duration_Value "4m";
   D06: duration  := Duration_Value "30s";

   D07: duration  := Duration_Value "7m6s123ms";
   D08: duration  := Duration_Value "5d5h3m6.5s";
   D09: duration  := Duration_Value "1h30m";
   D10: duration  := Duration_Value "2h15m30s";

   D11: duration  := Duration_Value "12.345s";
   D12: duration  := Duration_Value "0";
   D13: duration  := Duration_Value "3600s";
   D14: duration  := Duration_Value "1h_30m";
   D15: duration  := Duration_Value "2.5h";

   Sink: boolean  := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sink = True;

ENDDEF (*BasePicture*);
