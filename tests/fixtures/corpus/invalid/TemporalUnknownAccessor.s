"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-15-12:00:00.000, name: TemporalUnknownAccessor"
(* INVALID: only the real temporal component accessors are allowed. Expected: SL-V019 for each unknown field. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Stamp: time := Time_Value "2026-01-01-00:00:00.000";
   Elapsed: duration := Duration_Value "1s";
   Flag: boolean := False;

ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Flag = Stamp.Bogus;
      Flag = Elapsed.Days.Bogus;


ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
