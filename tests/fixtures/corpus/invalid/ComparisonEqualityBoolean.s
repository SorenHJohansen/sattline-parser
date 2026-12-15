"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: ComparisonEqualityBoolean"
(* INVALID: all six ordinary comparisons require numeric operands, including equality. Expected: SL-V028 for each operand. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   FlagA: boolean := False;
   FlagB: boolean := True;
   Sink: boolean := False;

ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sink = FlagA == FlagB;


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
