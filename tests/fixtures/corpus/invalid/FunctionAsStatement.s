"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: FunctionAsStatement"
(* INVALID: A function result cannot form a statement.
   Abs is a function returning Integer, so its result must be used as a value
   rather than called as a statement.
   Expected: strict syntax-check fails at stage "validation" (SL-V061). *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   I: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   Abs(I);
ENDDEF (*BasePicture*);
