"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: TemporalVsNumericCompare"
(* INVALID: a duration or time operand compared against a numeric literal.
   Every ordinary comparison requires numeric operands, so temporal operands
   reject whether the other side is numeric or temporal.
   Expected: strict validation reports SL-V028 for each comparison. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   TimerType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Timeout: duration := Duration_Value "0";

   LOCALVARIABLES
   Elapsed: duration := Duration_Value "0";
   Stamp: time := Time_Value "1984-01-01-00:00:00.000";
   Expired: boolean := False;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK TimerEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Expired = (Elapsed == 5) OR (Elapsed > 2.5) OR (Stamp == 5);

   ENDDEF (*TimerType*);

ModuleDef

ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
